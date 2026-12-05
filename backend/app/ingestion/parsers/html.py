"""Website page extraction with BeautifulSoup: main text only (script, style, navigation and
page chrome are dropped), headings with heading path, paragraphs, list items and tables."""

from bs4 import BeautifulSoup, Tag

from app.domain.contracts import Block, BlockKind, ExtractedDocument, Location
from app.domain.contracts import SourceType as ST
from app.ingestion.parsers.base import Builder, SourceMeta
from app.ingestion.text import clean

PARSER_VERSION = "html-1"
DROP = (
    "script",
    "style",
    "noscript",
    "template",
    "nav",
    "header",
    "footer",
    "aside",
    "form",
    "svg",
    "iframe",
    "object",
    "embed",
    "button",
)
CONTENT = ("h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "table", "blockquote", "pre", "dd", "dt")
MAX_TABLE_ROWS = 500


def _links_root(soup: BeautifulSoup) -> Tag:
    main = soup.find("main") or soup.find(None, {"role": "main"}) or soup.body or soup
    return main if isinstance(main, Tag) else soup


def parse_html(html: str, meta: SourceMeta) -> tuple[ExtractedDocument, list[str]]:
    """Returns the extracted page and its raw link targets (navigation links included; the
    crawler resolves and filters them). One parse serves both."""
    soup = BeautifulSoup(html, "lxml")
    links = [
        a["href"].strip()
        for a in soup.find_all("a", href=True)
        if isinstance(a["href"], str) and "nofollow" not in (a.get("rel") or [])
    ]
    title_tag = soup.find("title")
    title = clean(title_tag.get_text(" ")) if title_tag else None
    for tag in soup.find_all(DROP):
        tag.decompose()
    root = _links_root(soup)
    builder = Builder()
    path: list[tuple[int, str]] = []
    seen: set[str] = set()
    for element in root.find_all(CONTENT):
        name = element.name
        if name != "table" and element.find_parent("table") is not None:
            continue
        if name == "li" and element.find(["li", "p"]) is not None:
            continue  # nested content is emitted by the inner elements
        if name in ("p", "blockquote", "dd") and element.find_parent("li") is not None:
            continue
        location_path = tuple(t for _, t in path)
        if name == "table":
            rows = [
                tuple(clean(c.get_text(" "), limit=2000) for c in tr.find_all(["th", "td"]))
                for tr in element.find_all("tr")[:MAX_TABLE_ROWS]
            ]
            rows = [r for r in rows if any(r)]
            if rows:
                builder.add(
                    Block(
                        kind=BlockKind.TABLE,
                        headers=rows[0],
                        rows=tuple(rows[1:]),
                        location=Location(url=meta.url, heading_path=location_path),
                    )
                )
            continue
        text = clean(element.get_text(" "), multiline=name == "pre")
        if not text or text in seen:
            continue
        seen.add(text)
        if name[0] == "h" and name[1:].isdigit():
            level = int(name[1:])
            while path and path[-1][0] >= level:
                path.pop()
            path.append((level, text[:200]))
            kind = BlockKind.HEADING
            location_path = tuple(t for _, t in path)
        else:
            kind = BlockKind.LIST_ITEM if name == "li" else BlockKind.PARAGRAPH
        builder.add(
            Block(kind=kind, text=text, location=Location(url=meta.url, heading_path=location_path))
        )
    if not builder.blocks:  # layout built from <div>s only: fall back to visible text lines
        for line in root.get_text("\n").splitlines():
            text = clean(line)
            if len(text) >= 3 and text not in seen:
                seen.add(text)
                builder.add(
                    Block(kind=BlockKind.PARAGRAPH, text=text, location=Location(url=meta.url))
                )
    document = builder.document(
        meta,
        source_type=ST.WEBSITE,
        parser_version=PARSER_VERSION,
        coverage=1.0 if builder.blocks else 0.0,
        title=title,
    )
    return document, links
