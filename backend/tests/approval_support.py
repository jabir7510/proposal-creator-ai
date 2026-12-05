"""Approval/email (T5) test support: create proposals with a real PDF in storage.

The proposal-rendering track owns proposal creation and rendering, so these tests and the T5
Playwright spec create Proposal, ProposalRevision and ProposalArtifact rows directly.

CLI for the browser tests (prints JSON):
    python -m tests.approval_support seed --workspace-slug ainsurtech-demo
    python -m tests.approval_support revise --proposal-id <uuid>
"""

import argparse
import asyncio
import hashlib
import json
import uuid
from dataclasses import asdict, dataclass

import pymupdf
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.identity import Workspace
from app.models.proposals import (
    ArtifactKind,
    Proposal,
    ProposalArtifact,
    ProposalRevision,
    ProposalStatus,
)
from app.models.prospects import LeadSource, Prospect
from app.providers.storage import Keys, get_storage
from app.services import proposal_state

DEMO_LABEL = "Demonstration proposal - subject to AInsurtech review and approval"


@dataclass
class SeededProposal:
    workspace_id: str
    prospect_id: str
    proposal_id: str
    revision_id: str
    pdf_sha256: str
    pdf_key: str


def render_pdf(text: str) -> tuple[bytes, bytes]:
    """A small real PDF plus a PNG preview of its first page."""
    doc = pymupdf.open()  # type: ignore[no-untyped-call]
    page = doc.new_page(width=595, height=842)
    page.insert_text((60, 80), "Fictional Insurer Ltd - proposal", fontsize=16)
    page.insert_text((60, 110), text, fontsize=11)
    page.insert_text((60, 130), DEMO_LABEL, fontsize=9)
    png = page.get_pixmap(dpi=30).tobytes("png")  # type: ignore[no-untyped-call]
    pdf = doc.tobytes()  # type: ignore[no-untyped-call]
    doc.close()  # type: ignore[no-untyped-call]
    return pdf, png


def _content(title: str, number: int) -> tuple[dict[str, object], str]:
    content: dict[str, object] = {
        "schema_version": 1,
        "title": title,
        "revision_number": number,
        "demo_label": DEMO_LABEL,
        "nonce": uuid.uuid4().hex,
    }
    canonical = json.dumps(content, sort_keys=True, separators=(",", ":"))
    return content, hashlib.sha256(canonical.encode()).hexdigest()


async def _add_revision(
    session: AsyncSession, proposal: Proposal, number: int, actor_id: uuid.UUID | None
) -> tuple[ProposalRevision, ProposalArtifact]:
    content, digest = _content(proposal.title, number)
    revision = ProposalRevision(
        id=uuid.uuid4(),
        workspace_id=proposal.workspace_id,
        proposal_id=proposal.id,
        number=number,
        content=content,
        content_hash=digest,
        created_by=actor_id,
    )
    session.add(revision)
    await session.flush()  # no mapped relationships, so order inserts explicitly
    storage = get_storage()
    pdf_bytes, png = render_pdf(f"Revision {number} - {uuid.uuid4().hex[:8]}")
    ws, prospect = proposal.workspace_id, proposal.prospect_id
    pdf_key = Keys.proposal(ws, prospect, proposal.id, number, "proposal.pdf")
    png_key = Keys.proposal(ws, prospect, proposal.id, number, "preview-1.png")
    sha = await storage.put_bytes(storage.artifacts, pdf_key, pdf_bytes, "application/pdf")
    png_sha = await storage.put_bytes(storage.artifacts, png_key, png, "image/png")
    pdf = ProposalArtifact(
        id=uuid.uuid4(),
        workspace_id=ws,
        revision_id=revision.id,
        kind=ArtifactKind.PDF,
        page=0,
        object_key=pdf_key,
        sha256=sha,
        size_bytes=len(pdf_bytes),
        template_version="test",
        renderer_version="test",
        slide_count=1,
    )
    preview = ProposalArtifact(
        id=uuid.uuid4(),
        workspace_id=ws,
        revision_id=revision.id,
        kind=ArtifactKind.PREVIEW_PNG,
        page=1,
        object_key=png_key,
        sha256=png_sha,
        size_bytes=len(png),
        template_version="test",
        renderer_version="test",
    )
    session.add_all([pdf, preview])
    proposal.current_revision_number = number
    return revision, pdf


async def create_proposal(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    *,
    owner_id: uuid.UUID | None = None,
    prospect_id: uuid.UUID | None = None,
    title: str = "Claims modernisation proposal",
    with_revision: bool = True,
) -> SeededProposal:
    if prospect_id is None:
        prospect = Prospect(
            id=uuid.uuid4(),
            workspace_id=workspace_id,
            company_name="Fictional Insurer Ltd",
            lead_source=LeadSource.MANUAL,
        )
        session.add(prospect)
        await session.flush()
        prospect_id = prospect.id
    proposal = Proposal(
        id=uuid.uuid4(),
        workspace_id=workspace_id,
        prospect_id=prospect_id,
        title=title,
        status=ProposalStatus.DRAFT,
        current_revision_number=0,
        owner_id=owner_id,
    )
    session.add(proposal)
    await session.flush()
    revision_id, sha, key = "", "", ""
    if with_revision:
        revision, pdf = await _add_revision(session, proposal, 1, owner_id)
        revision_id, sha, key = str(revision.id), pdf.sha256, pdf.object_key
    await session.commit()
    return SeededProposal(
        str(workspace_id), str(prospect_id), str(proposal.id), revision_id, sha, key
    )


async def revise(
    session: AsyncSession, proposal_id: uuid.UUID, actor_id: uuid.UUID | None = None
) -> SeededProposal:
    """What an edit does: a new immutable revision plus approval invalidation."""
    proposal = await session.get_one(
        Proposal, proposal_id, with_for_update=True, populate_existing=True
    )
    previous = await session.scalar(
        select(ProposalRevision).where(
            ProposalRevision.proposal_id == proposal.id,
            ProposalRevision.number == proposal.current_revision_number,
        )
    )
    revision, pdf = await _add_revision(
        session, proposal, proposal.current_revision_number + 1, actor_id
    )
    await proposal_state.on_new_revision(session, proposal, previous, actor_id)
    await session.commit()
    return SeededProposal(
        str(proposal.workspace_id),
        str(proposal.prospect_id),
        str(proposal.id),
        str(revision.id),
        pdf.sha256,
        pdf.object_key,
    )


async def _main(args: argparse.Namespace) -> SeededProposal:
    from app.db.session import get_engine, get_sessionmaker

    try:
        async with get_sessionmaker()() as session:
            if args.command == "seed":
                ws = await session.scalar(
                    select(Workspace.id).where(Workspace.slug == args.workspace_slug)
                )
                if ws is None:
                    raise SystemExit("workspace not found; run make seed")
                return await create_proposal(session, ws, title=args.title)
            return await revise(session, uuid.UUID(args.proposal_id))
    finally:
        await get_engine().dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    seed = sub.add_parser("seed")
    seed.add_argument("--workspace-slug", default="ainsurtech-demo")
    seed.add_argument("--title", default="Claims modernisation proposal")
    rev = sub.add_parser("revise")
    rev.add_argument("--proposal-id", required=True)
    print(json.dumps(asdict(asyncio.run(_main(parser.parse_args())))))
