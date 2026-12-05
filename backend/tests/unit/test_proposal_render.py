"""Deterministic PPTX renderer: slide budget, overflow, demo label, logo, citations, no AI."""

import ast
import dataclasses
import io
import subprocess
import sys
from pathlib import Path

import pytest
from pptx import Presentation

from app.domain.contracts import Claim
from app.proposals.render.check import check_deck
from app.proposals.render.convert import ConversionError, pdf_previews, pptx_to_pdf, soffice_path
from app.proposals.render.deck import render_deck
from app.proposals.render.tokens import load_tokens
from tests.proposal_samples import content, fake_pdf

BACKEND = Path(__file__).resolve().parents[2]


def _slide_texts(data: bytes) -> list[str]:
    prs = Presentation(io.BytesIO(data))
    out = []
    for slide in prs.slides:
        parts = []
        for shape in slide.shapes:
            if shape.has_text_frame:
                parts.append(shape.text_frame.text)
            if shape.has_table:
                parts.extend(c.text_frame.text for row in shape.table.rows for c in row.cells)
        out.append("\n".join(parts))
    return out


@pytest.mark.parametrize(
    ("label", "kwargs"),
    [
        ("pending inputs", {"with_estimate": False, "with_summary": False}),
        ("small", {"scale": 1}),
        ("priced", {"scale": 1, "priced": True}),
        ("large", {"scale": 4, "priced": True}),
        ("very large", {"scale": 10}),
    ],
)
def test_slide_count_in_budget_and_no_overflow(label: str, kwargs: dict[str, object]) -> None:
    c = content(**kwargs)  # type: ignore[arg-type]
    deck = render_deck(c)
    assert 8 <= deck.slide_count <= 14, label
    # Re-measured from the file with the bundled font's real metrics.
    assert check_deck(deck.pptx, c.demo_label) == []
    texts = _slide_texts(deck.pptx)
    assert len(texts) == deck.slide_count
    assert all(c.demo_label in t for t in texts)


def test_long_content_is_truncated_with_reviewer_warning() -> None:
    deck = render_deck(content(scale=10))
    assert deck.warnings  # reviewers are told what did not fit
    assert any("Reviewer note" in t for t in _slide_texts(deck.pptx))


def test_single_huge_claim_is_shortened_not_overflowing() -> None:
    c = content()
    huge = Claim(text="word " * 3000, basis="recommendation")
    c = c.model_copy(update={"executive_summary": (huge,)})
    deck = render_deck(c)
    assert check_deck(deck.pptx, c.demo_label) == []
    assert any("shortened" in w for w in deck.warnings)


def test_unicode_and_unbroken_words_fit() -> None:
    c = content()
    odd = Claim(text="Ünïcödé ﬁnance \u2013 " + "x" * 400 + " 東京 保険", basis="assumption")
    c = c.model_copy(update={"understanding": (odd,), "title": "Proposta \u2013 Açaí • 保険"})
    deck = render_deck(c)
    assert check_deck(deck.pptx, c.demo_label) == []


def test_logo_on_every_slide_and_placeholder_when_missing() -> None:
    c = content()
    prs = Presentation(io.BytesIO(render_deck(c).pptx))
    assert all(any(s.shape_type == 13 for s in slide.shapes) for slide in prs.slides)  # PICTURE
    no_logo = dataclasses.replace(load_tokens(), logo_path=None)
    texts = _slide_texts(render_deck(c, no_logo).pptx)
    assert all("logo placeholder" in t for t in texts)


def test_citations_are_footnote_labels() -> None:
    texts = _slide_texts(render_deck(content()).pptx)
    summary = next(t for t in texts if "Executive summary" in t)
    assert "[1]" in summary and "Sources: [1] RFP.pdf p.1" in summary
    appendix = next(t for t in texts if "Appendix" in t)
    assert "Evidence and sources" in appendix


@pytest.mark.parametrize(
    ("kwargs", "expected", "absent"),
    [
        ({"priced": True}, "USD 241,500.00", "Commercial estimate pending"),
        ({"priced": False}, "Commercial estimate pending", "241,500"),
        ({"with_estimate": False}, "Estimate pending", "Total ("),
    ],
)
def test_commercial_slide_never_invents_prices(
    kwargs: dict[str, object], expected: str, absent: str
) -> None:
    texts = _slide_texts(render_deck(content(**kwargs)).pptx)  # type: ignore[arg-type]
    commercial = next(t for t in texts if "Effort and commercial estimate" in t)
    assert expected in commercial
    assert absent not in commercial


def test_render_is_deterministic() -> None:
    c = content(scale=2, priced=True)
    first, second = render_deck(c), render_deck(c)
    assert _slide_texts(first.pptx) == _slide_texts(second.pptx)
    a = Presentation(io.BytesIO(first.pptx))
    b = Presentation(io.BytesIO(second.pptx))
    for sa, sb in zip(a.slides, b.slides, strict=True):
        assert sa._element.xml == sb._element.xml


def test_renderer_never_imports_ai() -> None:
    """Static: no module in the renderer or render service imports the AI provider. Dynamic:
    importing them in a fresh interpreter loads no AI module."""
    files = [
        *(BACKEND / "app" / "proposals").rglob("*.py"),
        BACKEND / "app" / "services" / "proposal_render.py",
        BACKEND / "app" / "workers" / "tasks_proposals.py",
    ]
    for path in files:
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            for name in names:
                assert not name.startswith(("app.providers.ai", "google")), (path, name)
    code = (
        "import sys, app.proposals.render.deck, app.proposals.render.check, "
        "app.proposals.render.convert, app.services.proposal_render;"
        "bad=[m for m in sys.modules if m.startswith(('app.providers.ai','google.genai'))];"
        "assert not bad, bad"
    )
    subprocess.run([sys.executable, "-c", code], check=True, cwd=BACKEND)  # noqa: S603


def test_previews_render_every_pdf_page() -> None:
    pngs = pdf_previews(fake_pdf(3))
    assert len(pngs) == 3 and all(p.startswith(b"\x89PNG") for p in pngs)


async def test_missing_libreoffice_is_a_clear_error() -> None:
    with pytest.raises(ConversionError) as err:
        await pptx_to_pdf(b"x", time_limit=5, binary="definitely-not-soffice")
    assert err.value.code == "renderer_unavailable"


@pytest.mark.skipif(soffice_path() is None, reason="LibreOffice runs in the documents image")
async def test_pdf_conversion_matches_slides() -> None:
    deck = render_deck(content())
    pdf = await pptx_to_pdf(deck.pptx, time_limit=120)
    assert len(pdf_previews(pdf)) == deck.slide_count
