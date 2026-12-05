"""Token-aware chunking of an `ExtractedDocument` (pure: no I/O).

- Paragraphs and list items are packed into chunks of at most `max_tokens`, with roughly
  `overlap_tokens` of trailing context repeated at the start of the next chunk.
- Every chunk carries its heading path; headings themselves start a new chunk.
- Tables are split into row groups and every group repeats the header row.
- Hidden content is never indexed (it is not authoritative without review).
"""

import hashlib
import re
import unicodedata
import uuid
from dataclasses import dataclass, field

from app.domain.contracts import Block, BlockKind, ExtractedDocument, Location

CHUNKER_VERSION = "chunker-v1"
_TOKEN = re.compile(r"\w+|[^\w\s]", re.UNICODE)
_SENTENCE = re.compile(r"(?<=[.!?;])\s+")
_WS = re.compile(r"\s+")
_NAMESPACE = uuid.UUID("6f1c7a52-5d0e-4b8e-9a77-1d1a0f6b2c31")


def normalise(text: str) -> str:
    """NFKC, no control characters, single spaces. The basis of every text hash."""
    text = unicodedata.normalize("NFKC", text)
    text = "".join(ch if ch.isprintable() or ch in "\n\t" else " " for ch in text)
    return _WS.sub(" ", text).strip()


def text_hash(text: str) -> str:
    return hashlib.sha256(normalise(text).encode()).hexdigest()


def count_tokens(text: str) -> int:
    """Conservative estimate: word/punctuation pieces, or 1 token per 4 characters if larger."""
    return max(len(_TOKEN.findall(text)), (len(text) + 3) // 4)


def chunk_id(workspace_id: uuid.UUID, source_id: uuid.UUID, revision: int, index: int) -> uuid.UUID:
    """Deterministic, so re-indexing the same revision upserts the same vectors."""
    return uuid.uuid5(_NAMESPACE, f"{workspace_id}:{source_id}:{revision}:{index}")


@dataclass
class ChunkDraft:
    index: int
    text: str
    token_count: int
    text_hash: str
    heading_path: tuple[str, ...]
    location: dict[str, object] = field(default_factory=dict)


@dataclass
class _Unit:
    text: str
    tokens: int
    location: Location


def _split_long(text: str, max_tokens: int) -> list[str]:
    """Splits text over the budget at sentence boundaries, then at word boundaries."""
    if count_tokens(text) <= max_tokens:
        return [text]
    pieces: list[str] = []
    current: list[str] = []
    for sentence in _SENTENCE.split(text):
        words = sentence.split(" ")
        for word in words:
            candidate = " ".join([*current, word])
            if current and count_tokens(candidate) > max_tokens:
                pieces.append(" ".join(current))
                current = [word]
            else:
                current.append(word)
    if current:
        pieces.append(" ".join(current))
    # A single "word" longer than the budget (e.g. base64) is cut by characters.
    out: list[str] = []
    for piece in pieces:
        while count_tokens(piece) > max_tokens:
            out.append(piece[: max_tokens * 4])
            piece = piece[max_tokens * 4 :]
        if piece:
            out.append(piece)
    return out


def _location_dict(
    first: Location, last: Location, heading_path: tuple[str, ...]
) -> dict[str, object]:
    loc = first.model_dump(mode="json", exclude_none=True, exclude={"heading_path"})
    if last.page and first.page and last.page != first.page:
        loc["page_end"] = last.page
    if last.row_end is not None or last.row_start is not None:
        loc["row_end"] = last.row_end if last.row_end is not None else last.row_start
    if heading_path:
        loc["heading_path"] = list(heading_path)
    return loc


class _Builder:
    def __init__(self, max_tokens: int, overlap_tokens: int) -> None:
        self.max_tokens = max_tokens
        self.overlap = min(overlap_tokens, max_tokens // 2)
        self.chunks: list[ChunkDraft] = []
        self.units: list[_Unit] = []
        self.heading_path: tuple[str, ...] = ()

    def _prefix(self) -> str:
        return f"Section: {' > '.join(self.heading_path)}\n" if self.heading_path else ""

    def _budget(self) -> int:
        return max(20, self.max_tokens - count_tokens(self._prefix()))

    def _emit(self, body: str, first: Location, last: Location) -> None:
        text = (self._prefix() + body).strip()
        if not normalise(text):
            return
        self.chunks.append(
            ChunkDraft(
                index=len(self.chunks),
                text=text,
                token_count=count_tokens(text),
                text_hash=text_hash(text),
                heading_path=self.heading_path,
                location=_location_dict(first, last, self.heading_path),
            )
        )

    def flush(self, keep_overlap: bool = False) -> None:
        if not self.units:
            return
        self._emit(
            "\n".join(u.text for u in self.units), self.units[0].location, self.units[-1].location
        )
        carry: list[_Unit] = []
        if keep_overlap and self.overlap:
            total = 0
            for unit in reversed(self.units):
                if total + unit.tokens > self.overlap:
                    break
                carry.insert(0, unit)
                total += unit.tokens
        self.units = carry

    def add_text(self, text: str, location: Location) -> None:
        for piece in _split_long(text, self._budget()):
            tokens = count_tokens(piece)
            used = sum(u.tokens for u in self.units)
            if self.units and used + tokens > self._budget():
                self.flush(keep_overlap=True)
                # The overlap plus this piece must still fit; otherwise drop the overlap.
                if sum(u.tokens for u in self.units) + tokens > self._budget():
                    self.units = []
            self.units.append(_Unit(piece, tokens, location))

    def set_heading(self, path: tuple[str, ...]) -> None:
        if path != self.heading_path:
            self.flush()
            self.heading_path = path

    def add_table(self, block: Block) -> None:
        self.flush()
        headers = [h.strip() for h in block.headers]
        header_line = " | ".join(headers)
        rows = [" | ".join(c.strip() for c in row) for row in block.rows]
        if not rows and block.text:
            self.add_text(block.text, block.location)
            self.flush()
            return
        budget = self._budget() - count_tokens(header_line) - 2
        first_row = block.location.row_start if block.location.row_start is not None else 1

        def emit(group: list[str], start: int, end: int) -> None:
            first = block.location.model_copy(update={"row_start": first_row + start})
            last = block.location.model_copy(update={"row_end": first_row + end})
            body = "\n".join(([f"Columns: {header_line}"] if header_line else []) + group)
            self._emit(body, first, last)

        group: list[str] = []
        start = 0
        for i, raw in enumerate(rows):
            row = raw if count_tokens(raw) <= budget else _split_long(raw, max(budget, 20))[0]
            if group and count_tokens("\n".join([*group, row])) > budget:
                emit(group, start, i - 1)
                group, start = [], i
            group.append(row)
        if group:
            emit(group, start, len(rows) - 1)


def chunk_document(
    doc: ExtractedDocument, max_tokens: int, overlap_tokens: int
) -> list[ChunkDraft]:
    builder = _Builder(max_tokens, overlap_tokens)
    title = normalise(doc.title or doc.filename or "")
    root: tuple[str, ...] = (title,) if title else ()
    for block in doc.blocks:
        if block.hidden:
            continue
        parents = tuple(n for n in (normalise(h) for h in block.location.heading_path) if n)
        if block.kind == BlockKind.HEADING:
            heading = normalise(block.text)
            if heading:
                if not parents and builder.heading_path[len(root) :]:
                    parents = builder.heading_path[len(root) : -1]  # sibling of the last heading
                if not parents or parents[-1] != heading:
                    parents = (*parents, heading)
                builder.set_heading(root + parents)
            continue
        if parents:
            builder.set_heading(root + parents)
        if block.kind == BlockKind.TABLE:
            builder.add_table(block)
            continue
        text = normalise(block.text)
        if not text:
            continue
        if block.kind == BlockKind.LIST_ITEM:
            text = f"- {text}"
        elif block.kind == BlockKind.NOTES:
            text = f"[Notes, not authoritative] {text}"
        builder.add_text(text, block.location)
    builder.flush()
    return builder.chunks
