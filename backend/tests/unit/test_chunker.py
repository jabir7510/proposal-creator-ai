"""Chunker provenance: pages, heading paths, table headers, row ranges, budgets, hidden content."""

import uuid

import pytest

from app.domain.contracts import (
    Block,
    BlockKind,
    ExtractedDocument,
    ExtractionStatus,
    KnowledgeDomain,
    Location,
    SourceType,
)
from app.rag.chunker import chunk_document, chunk_id, count_tokens, normalise, text_hash

WS, PROSPECT, SOURCE = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()


def doc(*blocks: Block, title: str = "RFP.pdf") -> ExtractedDocument:
    return ExtractedDocument(
        workspace_id=WS,
        prospect_id=PROSPECT,
        domain=KnowledgeDomain.PROSPECT,
        source_type=SourceType.PDF,
        source_id=SOURCE,
        source_revision=1,
        title=title,
        parser_version="test",
        status=ExtractionStatus.OK,
        coverage=1.0,
        blocks=blocks,
    )


def para(text: str, page: int | None = None, **loc: object) -> Block:
    return Block(kind=BlockKind.PARAGRAPH, text=text, location=Location(page=page, **loc))  # type: ignore[arg-type,unused-ignore]


def test_heading_path_and_page_are_kept() -> None:
    chunks = chunk_document(
        doc(
            Block(kind=BlockKind.HEADING, text="Requirements", location=Location(page=2)),
            para("Claims triage must be automated.", page=2),
            Block(kind=BlockKind.HEADING, text="Constraints", location=Location(page=3)),
            para("Data stays in the UAE.", page=3),
        ),
        max_tokens=200,
        overlap_tokens=20,
    )
    assert [c.heading_path for c in chunks] == [
        ("RFP.pdf", "Requirements"),
        ("RFP.pdf", "Constraints"),
    ]
    assert chunks[0].location["page"] == 2 and chunks[1].location["page"] == 3
    assert chunks[0].text.startswith("Section: RFP.pdf > Requirements\n")
    assert chunks[0].location["heading_path"] == ["RFP.pdf", "Requirements"]


def test_explicit_heading_path_from_extractor() -> None:
    chunks = chunk_document(
        doc(para("Volumes are high.", page=1, heading_path=("Annex", "Volumes"))),
        max_tokens=100,
        overlap_tokens=0,
    )
    assert chunks[0].heading_path == ("RFP.pdf", "Annex", "Volumes")


def test_long_text_respects_budget_with_overlap() -> None:
    sentences = [f"Sentence number {i} describes a claims workflow need." for i in range(80)]
    chunks = chunk_document(
        doc(*[para(s, page=1 + i // 20) for i, s in enumerate(sentences)]),
        max_tokens=120,
        overlap_tokens=30,
    )
    assert len(chunks) > 3
    assert all(c.token_count <= 120 for c in chunks)
    # Overlap: the last sentence of a chunk reappears at the start of the next one.
    first_tail = chunks[0].text.splitlines()[-1]
    assert first_tail in chunks[1].text
    # Page range is recorded when a chunk spans pages.
    assert any("page_end" in c.location for c in chunks)


def test_single_huge_paragraph_is_split() -> None:
    chunks = chunk_document(doc(para("word " * 5000, page=1)), max_tokens=200, overlap_tokens=0)
    assert len(chunks) >= 25 and all(c.token_count <= 200 for c in chunks)


def test_table_rows_keep_headers_and_row_ranges() -> None:
    rows = tuple((f"Line {i}", str(i * 100), str(i)) for i in range(60))
    table = Block(
        kind=BlockKind.TABLE,
        headers=("Line of business", "Annual claims", "Users"),
        rows=rows,
        location=Location(sheet="Volumes", row_start=2),
    )
    chunks = chunk_document(doc(table), max_tokens=100, overlap_tokens=10)
    assert len(chunks) > 2
    for c in chunks:
        assert "Columns: Line of business | Annual claims | Users" in c.text
        assert c.location["sheet"] == "Volumes"
    assert chunks[0].location["row_start"] == 2
    assert chunks[-1].location["row_end"] == 61
    covered = "\n".join(c.text for c in chunks)
    assert all(f"Line {i} |" in covered for i in range(60))


def test_hidden_blocks_are_never_indexed_and_notes_are_marked() -> None:
    chunks = chunk_document(
        doc(
            Block(kind=BlockKind.PARAGRAPH, text="SECRET hidden sheet value", hidden=True),
            Block(kind=BlockKind.NOTES, text="Speaker note about pricing"),
        ),
        max_tokens=100,
        overlap_tokens=0,
    )
    text = " ".join(c.text for c in chunks)
    assert "SECRET" not in text
    assert "[Notes, not authoritative]" in text


def test_unicode_and_whitespace_normalised() -> None:
    assert normalise("  \uff21\uff42\uff43\u0000 \t\n  def ") == "Abc def"
    assert text_hash("a  b") == text_hash(" a b ")
    assert count_tokens("") == 0
    assert chunk_document(doc(para("   ")), 100, 0) == []


@pytest.mark.parametrize("index", [0, 1, 7])
def test_chunk_ids_are_deterministic(index: int) -> None:
    assert chunk_id(WS, SOURCE, 1, index) == chunk_id(WS, SOURCE, 1, index)
    assert chunk_id(WS, SOURCE, 1, index) != chunk_id(WS, SOURCE, 2, index)
