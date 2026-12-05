"""Synthetic labelled corpus loading and retrieval/analysis metrics (pure functions).

Used by `scripts/evaluate_rag.py`, the demo indexing helper and tests.
"""

import uuid
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import yaml

from app.domain.contracts import (
    Block,
    BlockKind,
    ExtractedDocument,
    ExtractionStatus,
    KnowledgeDomain,
    Location,
    SourceType,
)

CORPUS_FILE = Path(__file__).resolve().parents[3] / "assets/rag_eval/corpus.yaml"
_NS = uuid.UUID("0b5e1d0c-9a8f-4f62-8f1d-3e7b9c2a4d10")


def load_corpus(path: Path = CORPUS_FILE) -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))
    return data


def source_id(workspace_id: uuid.UUID, doc_key: str) -> uuid.UUID:
    return uuid.uuid5(_NS, f"{workspace_id}:{doc_key}")


def build_document(
    workspace_id: uuid.UUID, prospect_id: uuid.UUID, doc: dict[str, Any], revision: int = 1
) -> ExtractedDocument:
    blocks = []
    for b in doc["blocks"]:
        location = Location(
            page=b.get("page"),
            sheet=b.get("sheet"),
            row_start=b.get("row_start"),
        )
        blocks.append(
            Block(
                kind=BlockKind(b["kind"]),
                text=b.get("text", ""),
                headers=tuple(b.get("headers", ())),
                rows=tuple(tuple(str(c) for c in r) for r in b.get("rows", ())),
                location=location,
                hidden=bool(b.get("hidden", False)),
            )
        )
    return ExtractedDocument(
        workspace_id=workspace_id,
        prospect_id=prospect_id,
        domain=KnowledgeDomain.PROSPECT,
        source_type=SourceType(doc["source_type"]),
        source_id=source_id(workspace_id, doc["key"]),
        source_revision=revision,
        title=doc["title"],
        filename=doc["title"],
        parser_version="eval-corpus-v1",
        status=ExtractionStatus.OK,
        coverage=1.0,
        blocks=tuple(blocks),
    )


def recall_precision(
    retrieved: list[uuid.UUID], relevant: set[uuid.UUID]
) -> tuple[float | None, float]:
    """(recall@k or None when nothing is relevant, precision@k)."""
    hits = sum(1 for r in retrieved if r in relevant)
    recall = hits / len(relevant) if relevant else None
    precision = hits / len(retrieved) if retrieved else 0.0
    return recall, precision


def mean(values: Iterable[float | None]) -> float:
    present = [v for v in values if v is not None]
    return round(sum(present) / len(present), 3) if present else 0.0
