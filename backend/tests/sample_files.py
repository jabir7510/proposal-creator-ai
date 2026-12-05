# mypy: disable-error-code="no-untyped-call"
"""Synthetic file builders for ingestion tests (track T1). Every file is generated in memory."""

import io
import zipfile
from typing import Any

import docx
import openpyxl  # type: ignore[import-untyped]
import pymupdf
from pptx import Presentation
from pptx.util import Inches

from app.providers.storage import ObjectInfo


def pdf(pages: list[tuple[str, list[str]]] | None = None) -> bytes:
    pages = pages or [
        ("Scope", ["The insurer needs claims automation.", "Brokers need a portal."]),
        ("Security", ["Data must stay in the EU."]),
    ]
    doc = pymupdf.open()
    for heading, paragraphs in pages:
        page = doc.new_page()
        page.insert_text((50, 72), heading, fontsize=20)
        y = 110
        for p in paragraphs:
            page.insert_text((50, y), p, fontsize=11)
            y += 30
    data: bytes = doc.tobytes()
    return data


def scanned_pdf() -> bytes:
    """Image-only pages: no text layer at all."""
    doc = pymupdf.open()
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 200, 100), False)
    pix.clear_with(200)
    for _ in range(2):
        page = doc.new_page()
        page.insert_image(pymupdf.Rect(50, 50, 450, 250), pixmap=pix)
    data: bytes = doc.tobytes()
    return data


def encrypted_pdf() -> bytes:
    doc = pymupdf.open()
    doc.new_page().insert_text((50, 72), "secret", fontsize=12)
    data: bytes = doc.tobytes(
        encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw="owner-pw", user_pw="user-pw"
    )
    return data


def docx_file() -> bytes:
    d = docx.Document()
    d.add_heading("Project Background", level=1)
    d.add_paragraph("Northwind Mutual is a fictional insurer.")
    d.add_heading("Requirements", level=2)
    d.add_paragraph("Automate FNOL intake.", style="List Bullet")
    table = d.add_table(rows=3, cols=2)
    for r, row in enumerate([("ID", "Need"), ("R1", "Portal"), ("R2", "Triage")]):
        for c, value in enumerate(row):
            table.cell(r, c).text = value
    out = io.BytesIO()
    d.save(out)
    return out.getvalue()


def xlsx_file() -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Requirements"
    ws.append(["ID", "Requirement", "Priority"])
    ws.append(["R1", "Claims portal", "Must"])
    ws.append(["R2", "Hidden draft", "Could"])
    ws.row_dimensions[3].hidden = True
    ws.append(["R3", "Reporting", "Should"])
    hidden = wb.create_sheet("Secret")
    hidden.sheet_state = "hidden"
    hidden.append(["Key", "Value"])
    hidden.append(["Budget", "1000"])
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def pptx_file() -> bytes:
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[1])
    slide.shapes.title.text = "Current Challenges"
    slide.placeholders[1].text = "Manual claims triage"
    slide.notes_slide.notes_text_frame.text = "Speaker note: budget is tight"
    slide2 = prs.slides.add_slide(prs.slide_layouts[5])
    slide2.shapes.title.text = "Volumes"
    table = slide2.shapes.add_table(2, 2, Inches(1), Inches(2), Inches(4), Inches(1)).table
    table.cell(0, 0).text, table.cell(0, 1).text = "Line", "Policies"
    table.cell(1, 0).text, table.cell(1, 1).text = "Motor", "120000"
    out = io.BytesIO()
    prs.save(out)
    return out.getvalue()


def csv_file(delimiter: str = ",", encoding: str = "utf-8") -> bytes:
    rows = [["ID", "Need", "Priority"], ["R1", "Café portal", "Must"], ["R2", "Triage", "Should"]]
    return "\n".join(delimiter.join(r) for r in rows).encode(encoding)


def zip_with(entries: dict[str, bytes], *, compression: int = zipfile.ZIP_DEFLATED) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", compression) as z:
        for name, data in entries.items():
            z.writestr(name, data)
    return out.getvalue()


def ooxml_with(
    extension: str, extra: dict[str, bytes], content_types: bytes | None = None
) -> bytes:
    main = {"docx": "word/document.xml", "xlsx": "xl/workbook.xml", "pptx": "ppt/presentation.xml"}
    entries = {
        "[Content_Types].xml": content_types or b"<Types/>",
        main[extension]: b"<x/>",
        **extra,
    }
    return zip_with(entries)


def encrypted_ooxml() -> bytes:
    return (
        b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
        + b"\x00" * 200
        + "EncryptionInfo".encode("utf-16-le")
        + b"\x00" * 200
    )


EXE = b"MZ\x90\x00" + b"\x00" * 60 + b"This program cannot be run in DOS mode."


class FakeStorage:
    """In-memory stand-in for ObjectStorage (same async interface)."""

    uploads = "uploads"
    artifacts = "artifacts"

    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], bytes] = {}

    async def put_bytes(
        self, bucket: str, key: str, data: bytes, content_type: str, metadata: Any = None
    ) -> str:
        self.objects[(bucket, key)] = data
        return ""

    async def get_bytes(self, bucket: str, key: str, max_bytes: int | None = None) -> bytes:
        data = self.objects[(bucket, key)]
        if max_bytes is not None and len(data) > max_bytes:
            raise ValueError("object exceeds the allowed size")
        return data

    async def head(self, bucket: str, key: str) -> ObjectInfo | None:
        data = self.objects.get((bucket, key))
        return None if data is None else ObjectInfo(len(data), None, {})

    async def delete(self, bucket: str, key: str) -> None:
        self.objects.pop((bucket, key), None)

    async def delete_prefix(self, bucket: str, prefix: str) -> int:
        keys = [k for k in self.objects if k[0] == bucket and k[1].startswith(prefix)]
        for k in keys:
            del self.objects[k]
        return len(keys)

    async def presign_put(self, bucket: str, key: str, content_type: str) -> str:
        return f"https://storage.test/{bucket}/{key}?signed"

    async def presign_get(self, bucket: str, key: str, download_name: str | None = None) -> str:
        return f"https://storage.test/{bucket}/{key}?get"
