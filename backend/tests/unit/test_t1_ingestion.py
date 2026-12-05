"""File validation and per-format extraction provenance (track T1)."""

import uuid
import zipfile

import pytest

from app.domain.contracts import BlockKind, ExtractionStatus, SourceType
from app.ingestion.errors import FileRejectedError, RejectReason, reject_message
from app.ingestion.formats import extension_of
from app.ingestion.parsers import Caps, SourceMeta, parse_file
from app.ingestion.parsers.html import parse_html
from app.ingestion.text import decode_text
from app.ingestion.validation import Limits, validate
from tests import sample_files as files

LIMITS = Limits(
    max_bytes=5 * 1024 * 1024,
    max_entries=50,
    max_uncompressed=4 * 1024 * 1024,
    max_ratio=100,
    max_pdf_pages=20,
)
META = SourceMeta(uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), 1, filename="f")


def _reject(data: bytes, ext: str, limits: Limits = LIMITS) -> RejectReason:
    with pytest.raises(FileRejectedError) as info:
        validate(data, ext, limits)
    return info.value.reason


@pytest.mark.parametrize(
    ("ext", "build"),
    [
        ("pdf", files.pdf),
        ("docx", files.docx_file),
        ("xlsx", files.xlsx_file),
        ("pptx", files.pptx_file),
        ("csv", files.csv_file),
        ("txt", lambda: b"Plain text\n\nSecond paragraph"),
    ],
)
def test_valid_files_pass(ext: str, build: object) -> None:
    validate(build(), ext, LIMITS)  # type: ignore[operator]


@pytest.mark.parametrize(
    ("data", "ext", "reason"),
    [
        (files.EXE, "pdf", RejectReason.SIGNATURE_MISMATCH),  # EXE renamed to .pdf
        (files.EXE, "txt", RejectReason.SIGNATURE_MISMATCH),
        (files.pdf(), "docx", RejectReason.SIGNATURE_MISMATCH),
        (files.docx_file(), "xlsx", RejectReason.SIGNATURE_MISMATCH),  # wrong OOXML kind
        (b"%PDF-1.7 garbage", "pdf", RejectReason.CORRUPT_FILE),
        (b"PK\x03\x04 not really a zip", "docx", RejectReason.CORRUPT_FILE),
        (b"", "pdf", RejectReason.EMPTY_FILE),
        (b"x" * (LIMITS.max_bytes + 1), "txt", RejectReason.FILE_TOO_LARGE),
        (files.encrypted_pdf(), "pdf", RejectReason.ENCRYPTED_FILE),
        (files.encrypted_ooxml(), "docx", RejectReason.ENCRYPTED_FILE),
        (
            b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 600,
            "xlsx",
            RejectReason.SIGNATURE_MISMATCH,
        ),
        (
            files.ooxml_with("xlsx", {"xl/vbaProject.bin": b"macro"}),
            "xlsx",
            RejectReason.MACRO_ENABLED,
        ),
        (
            files.ooxml_with(
                "docx",
                {},
                b'<Types><Override ContentType="application/vnd.ms-word.document'
                b'.macroEnabled.main+xml"/></Types>',
            ),
            "docx",
            RejectReason.MACRO_ENABLED,
        ),
        (
            files.ooxml_with("docx", {"../../evil.xml": b"x"}),
            "docx",
            RejectReason.ARCHIVE_UNSAFE_PATH,
        ),
        (
            files.ooxml_with("pptx", {"/etc/passwd": b"x"}),
            "pptx",
            RejectReason.ARCHIVE_UNSAFE_PATH,
        ),
        (  # zip bomb: 5 MB of zeros deflates to a few KB (ratio far above 100)
            files.ooxml_with("xlsx", {"xl/worksheets/sheet1.xml": b"\x00" * 5_000_000}),
            "xlsx",
            RejectReason.ARCHIVE_TOO_LARGE,
        ),
        (  # too many entries
            files.ooxml_with("docx", {f"word/media/{i}.xml": b"x" for i in range(60)}),
            "docx",
            RejectReason.ARCHIVE_TOO_LARGE,
        ),
        (b"a,b\n\x00\x01\x02", "csv", RejectReason.SIGNATURE_MISMATCH),
    ],
)
def test_unsafe_or_spoofed_files_are_rejected(data: bytes, ext: str, reason: RejectReason) -> None:
    assert _reject(data, ext) == reason
    assert reject_message(reason.value)  # every code has a safe user message


def test_total_expansion_limit_without_high_ratio() -> None:
    stored = files.zip_with(
        {"[Content_Types].xml": b"<T/>", "word/document.xml": b"y" * 300_000},
        compression=zipfile.ZIP_STORED,
    )
    limits = Limits(5_000_000, 50, 200_000, 100, 20)
    assert _reject(stored, "docx", limits) == RejectReason.ARCHIVE_TOO_LARGE


def test_pdf_page_cap() -> None:
    many = files.pdf([(f"P{i}", ["text on the page here"]) for i in range(25)])
    assert _reject(many, "pdf") == RejectReason.TOO_MANY_PAGES


@pytest.mark.parametrize(
    ("name", "ext"),
    [
        ("report.PDF", "pdf"),
        ("a.b.xlsx", "xlsx"),
        ("../../x.docx", "docx"),
        ("evil.exe", None),
        ("archive.pdf.exe", None),
        ("noext", None),
        ("macro.xlsm", None),
        ("macro.docm", None),
    ],
)
def test_extension_allowlist(name: str, ext: str | None) -> None:
    assert extension_of(name) == ext


@pytest.mark.parametrize(
    ("data", "encoding"),
    [
        ("Café".encode(), "utf-8"),
        ("﻿Café".encode(), "utf-8-sig"),
        ("Café".encode("utf-16"), "utf-16"),
        ("Café".encode("cp1252"), "cp1252"),
    ],
)
def test_text_decoding(data: bytes, encoding: str) -> None:
    text, used = decode_text(data)
    assert text.lstrip("﻿") == "Café" and used == encoding


# --------------------------------------------------------------------------- provenance


def test_pdf_provenance_pages_and_headings() -> None:
    doc = parse_file("pdf", files.pdf(), META, Caps())
    assert doc.source_type == SourceType.PDF and doc.parser_version == "pdf-1"
    assert doc.status == ExtractionStatus.OK and doc.coverage == 1
    headings = [b for b in doc.blocks if b.kind == BlockKind.HEADING]
    assert [h.text for h in headings] == ["Scope", "Security"]
    eu = next(b for b in doc.blocks if "EU" in b.text)
    assert eu.location.page == 2 and eu.location.heading_path == ("Security",)


def test_scanned_pdf_is_ocr_required_never_empty_ok() -> None:
    doc = parse_file("pdf", files.scanned_pdf(), META, Caps())
    assert doc.status == ExtractionStatus.OCR_REQUIRED and doc.coverage == 0
    assert any(w.startswith("ocr_required_pages:1,2") for w in doc.warnings)


def test_docx_provenance() -> None:
    doc = parse_file("docx", files.docx_file(), META, Caps())
    assert doc.parser_version == "docx-1"
    item = next(b for b in doc.blocks if b.kind == BlockKind.LIST_ITEM)
    assert item.location.heading_path == ("Project Background", "Requirements")
    assert item.location.paragraph_index is not None
    table = next(b for b in doc.blocks if b.kind == BlockKind.TABLE)
    assert table.headers == ("ID", "Need") and table.location.table_index == 1
    assert table.rows == (("R1", "Portal"), ("R2", "Triage"))


def test_xlsx_provenance_and_hidden_flags() -> None:
    doc = parse_file("xlsx", files.xlsx_file(), META, Caps())
    tables = [b for b in doc.blocks if b.kind == BlockKind.TABLE]
    visible = [t for t in tables if not t.hidden]
    assert visible[0].headers == ("ID", "Requirement", "Priority")
    assert visible[0].location.sheet == "Requirements"
    assert visible[0].location.cell_range == "A2:C2"
    hidden_row = next(t for t in tables if t.location.row_start == 3)
    assert hidden_row.hidden and hidden_row.rows == (("R2", "Hidden draft", "Could"),)
    secret = [b for b in doc.blocks if b.location.sheet == "Secret"]
    assert secret and all(b.hidden for b in secret)
    assert "hidden_sheet:Secret" in doc.warnings and "hidden_rows:Requirements" in doc.warnings


def test_xlsx_cell_cap_marks_partial() -> None:
    doc = parse_file("xlsx", files.xlsx_file(), META, Caps(max_cells=3))
    assert doc.status == ExtractionStatus.PARTIAL
    assert any(w.startswith("row_cap_reached") or w == "cell_cap_reached" for w in doc.warnings)


@pytest.mark.parametrize(
    ("delimiter", "encoding"), [(",", "utf-8"), (";", "utf-8"), ("\t", "cp1252"), ("|", "utf-8")]
)
def test_csv_sniffing_and_rows(delimiter: str, encoding: str) -> None:
    doc = parse_file("csv", files.csv_file(delimiter, encoding), META, Caps())
    table = doc.blocks[0]
    assert table.headers == ("ID", "Need", "Priority")
    assert table.rows[0] == ("R1", "Café portal", "Must")
    assert (table.location.row_start, table.location.row_end) == (2, 3)


def test_csv_row_cap() -> None:
    data = ("a,b\n" + "".join(f"{i},{i}\n" for i in range(100))).encode()
    doc = parse_file("csv", data, META, Caps(max_rows_per_table=10))
    assert sum(len(b.rows) for b in doc.blocks) == 10 and doc.status == ExtractionStatus.PARTIAL


def test_pptx_provenance_and_notes() -> None:
    doc = parse_file("pptx", files.pptx_file(), META, Caps())
    title = doc.blocks[0]
    assert title.kind == BlockKind.HEADING and title.location.slide == 1
    notes = next(b for b in doc.blocks if b.kind == BlockKind.NOTES)
    assert notes.location.slide == 1 and "budget" in notes.text
    table = next(b for b in doc.blocks if b.kind == BlockKind.TABLE)
    assert table.location.slide == 2 and table.location.shape_index is not None
    assert table.rows == (("Motor", "120000"),)


def test_txt_headings_and_unicode() -> None:
    data = "# Überblick\n\nZeile   eins\u00a0 mit Leerzeichen\n\n## Détails\n\n- item".encode()
    doc = parse_file("txt", data, META, Caps())
    assert doc.blocks[1].text == "Zeile eins mit Leerzeichen"
    assert doc.blocks[-1].kind == BlockKind.LIST_ITEM
    assert doc.blocks[-1].location.heading_path == ("Überblick", "Détails")


def test_html_main_text_only_with_provenance() -> None:
    html = """<html><head><title>Acme Insurance</title><style>.x{}</style></head><body>
    <nav><a href="/about">About us</a></nav>
    <script>alert('x')</script>
    <main><h1>Claims</h1><p>We process claims fast.</p>
    <ul><li>Motor</li><li>Home</li></ul>
    <table><tr><th>Line</th><th>Share</th></tr><tr><td>Motor</td><td>60%</td></tr></table>
    <a href="https://other.example/x">x</a></main>
    <footer>Copyright</footer></body></html>"""
    meta = SourceMeta(uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), 1, url="https://acme.example/")
    doc, links = parse_html(html, meta)
    texts = [b.text for b in doc.blocks]
    assert doc.title == "Acme Insurance" and doc.source_type == SourceType.WEBSITE
    assert "We process claims fast." in texts and "Motor" in texts
    assert not any("alert" in t or "Copyright" in t or "About us" in t for t in texts)
    para = next(b for b in doc.blocks if b.text == "We process claims fast.")
    assert para.location.url == "https://acme.example/" and para.location.heading_path == (
        "Claims",
    )
    assert "/about" in links  # navigation still feeds the crawler frontier


def test_corrupt_content_after_validation_is_reported_as_corrupt() -> None:
    with pytest.raises(FileRejectedError) as info:
        parse_file("docx", files.ooxml_with("docx", {}), META, Caps())
    assert info.value.reason == RejectReason.CORRUPT_FILE
