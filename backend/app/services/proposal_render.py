"""Renders one proposal revision to PPTX, PDF and page previews (documents worker).

Idempotent: a revision that already has artifacts is not rendered again. No transaction is held
while rendering or uploading. Object keys contain the job ID, so a concurrent render of the same
revision can never overwrite the bytes another job's artifact rows describe; the loser deletes
its own objects.
"""

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import structlog
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.domain.contracts import ProposalContent
from app.models.proposals import ArtifactKind
from app.proposals.render import RENDERER_VERSION
from app.proposals.render.check import check_deck
from app.proposals.render.convert import ConversionError, pdf_previews, pptx_to_pdf
from app.proposals.render.deck import render_deck
from app.proposals.render.tokens import load_tokens
from app.providers.storage import Keys, get_storage
from app.repositories import proposals as repo
from app.services import audit

log = structlog.get_logger("proposal_render")
Progress = Callable[[int, str], Awaitable[None]]


@dataclass
class RenderFailure(Exception):
    code: str
    message: str
    transient: bool = False


async def render_revision(
    sessionmaker: async_sessionmaker[AsyncSession],
    *,
    job_id: uuid.UUID,
    workspace_id: uuid.UUID,
    revision_id: uuid.UUID,
    progress: Progress,
) -> dict[str, Any]:
    async with sessionmaker() as session:
        found = await repo.get_revision_by_id(session, workspace_id, revision_id)
        if found is None:
            raise RenderFailure("revision_not_found", "The proposal revision no longer exists")
        revision, proposal = found
        existing = await repo.list_artifacts(session, workspace_id, revision_id)
        if any(a.kind == ArtifactKind.PDF for a in existing):
            previous = await repo.latest_render_result(session, workspace_id, revision_id) or {}
            return {**previous, "reused": True}
        raw_content = revision.content
        number, prospect_id, proposal_id = revision.number, proposal.prospect_id, proposal.id

    try:
        content = ProposalContent.model_validate(raw_content)
    except ValidationError as exc:
        raise RenderFailure("invalid_content", "The proposal content failed validation") from exc

    await progress(10, "rendering_slides")
    try:
        tokens = load_tokens()
    except (OSError, ValueError, KeyError) as exc:
        raise RenderFailure("template_unavailable", "The proposal template is missing") from exc
    deck = await asyncio.to_thread(render_deck, content, tokens)
    problems = await asyncio.to_thread(check_deck, deck.pptx, content.demo_label, tokens)
    if problems:
        log.error("render_check_failed", problems=problems[:5])
        raise RenderFailure("render_check_failed", "The rendered deck failed its layout checks")

    await progress(35, "converting_pdf")
    settings = get_settings()
    try:
        pdf = await pptx_to_pdf(
            deck.pptx,
            time_limit=settings.renderer_timeout_seconds,
            binary=settings.renderer_soffice_binary,
        )
    except ConversionError as exc:
        transient = exc.code == "renderer_timeout"
        raise RenderFailure(exc.code, str(exc), transient=transient) from exc

    await progress(65, "rendering_previews")
    previews = await asyncio.to_thread(pdf_previews, pdf)
    if len(previews) != deck.slide_count:
        raise RenderFailure("page_count_mismatch", "The PDF page count does not match the slides")

    await progress(80, "storing")
    storage = get_storage()
    tag = job_id.hex[:12]

    def key(name: str) -> str:
        return Keys.proposal(workspace_id, prospect_id, proposal_id, number, f"{tag}-{name}")

    files: list[tuple[ArtifactKind, int, str, bytes, str]] = [
        (
            ArtifactKind.PPTX,
            0,
            key("proposal.pptx"),
            deck.pptx,
            "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        ),
        (ArtifactKind.PDF, 0, key("proposal.pdf"), pdf, "application/pdf"),
        *[
            (ArtifactKind.PREVIEW_PNG, page, key(f"page-{page:02d}.png"), png, "image/png")
            for page, png in enumerate(previews, start=1)
        ],
    ]
    meta = {"revision-id": str(revision_id), "renderer": RENDERER_VERSION}
    semaphore = asyncio.Semaphore(4)

    async def put(object_key: str, data: bytes, content_type: str) -> str:
        async with semaphore:
            return await storage.put_bytes(storage.artifacts, object_key, data, content_type, meta)

    digests = await asyncio.gather(*(put(k, d, ct) for _, _, k, d, ct in files))
    rows = [
        {
            "id": uuid.uuid4(),
            "workspace_id": workspace_id,
            "revision_id": revision_id,
            "kind": kind,
            "page": page,
            "object_key": object_key,
            "sha256": digest,
            "size_bytes": len(data),
            "template_version": deck.template_version,
            "renderer_version": deck.renderer_version,
            "slide_count": deck.slide_count if kind != ArtifactKind.PREVIEW_PNG else None,
        }
        for (kind, page, object_key, data, _), digest in zip(files, digests, strict=True)
    ]
    summary: dict[str, Any] = {
        "revision_number": number,
        "slide_count": deck.slide_count,
        "warnings": list(deck.warnings),
        "pptx_sha256": digests[0],
        "pdf_sha256": digests[1],
        "template_version": deck.template_version,
        "renderer_version": deck.renderer_version,
    }
    async with sessionmaker() as session:
        inserted = await repo.insert_artifacts(session, rows)
        if inserted != len(rows):
            await session.rollback()  # all of this job's rows or none of them
        else:
            audit.record(
                session,
                workspace_id=workspace_id,
                action="proposal.rendered",
                entity_type="proposal",
                entity_id=proposal_id,
                prospect_id=prospect_id,
                details={k: v for k, v in summary.items() if k != "warnings"},
            )
            await session.commit()
    if inserted != len(rows):
        # Another job rendered this revision first: keep its artifacts, remove ours.
        await asyncio.gather(*(storage.delete(storage.artifacts, k) for _, _, k, _, _ in files))
        async with sessionmaker() as session:
            previous = await repo.latest_render_result(session, workspace_id, revision_id) or {}
        return {**previous, "reused": True}
    return summary
