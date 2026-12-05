#!/usr/bin/env python3
"""Indexes synthetic documents for a prospect, standing in for the uploads/crawler pipeline:
writes an `ExtractedDocument` (content.json) to storage and enqueues `ingestion.index_source`
through the outbox, exactly as the ingestion track does.

    cd backend && PYTHONPATH=. uv run python ../scripts/index_demo_document.py \
        --prospect-id <uuid> [--sample gulf-mutual] [--workspace ainsurtech-demo]

Samples come from assets/rag_eval/corpus.yaml (fictional content). Prints the job IDs.
"""

import argparse
import asyncio
import sys
import uuid

from sqlalchemy import select

from app.db.session import get_engine, get_sessionmaker
from app.domain.contracts import INDEX_SOURCE_TASK
from app.models.identity import Workspace
from app.models.prospects import Prospect
from app.providers.storage import Keys, get_storage
from app.rag.evaluation import build_document, load_corpus
from app.services import jobs


async def main(prospect_id: uuid.UUID, sample: str, workspace_slug: str) -> int:
    corpus = load_corpus()
    prospect_spec = next((p for p in corpus["prospects"] if p["key"] == sample), None)
    if prospect_spec is None:
        print(f"unknown sample {sample}", file=sys.stderr)
        return 1
    storage = get_storage()
    async with get_sessionmaker()() as session:
        workspace_id = await session.scalar(
            select(Workspace.id).where(Workspace.slug == workspace_slug)
        )
        prospect = await session.scalar(
            select(Prospect).where(
                Prospect.workspace_id == workspace_id, Prospect.id == prospect_id
            )
        )
        if workspace_id is None or prospect is None:
            print("prospect not found in that workspace", file=sys.stderr)
            return 1
        job_ids = []
        for doc_spec in prospect_spec["documents"]:
            doc = build_document(workspace_id, prospect_id, doc_spec)
            key = Keys.extracted(workspace_id, prospect_id, doc.source_id, doc.source_revision)
            await storage.put_bytes(
                storage.uploads, key, doc.model_dump_json().encode(), "application/json"
            )
            job = jobs.create_job(
                session,
                workspace_id=workspace_id,
                job_type="ingestion.index",
                task_name=INDEX_SOURCE_TASK,
                queue="ingestion",
                prospect_id=prospect_id,
                entity_id=doc.source_id,
                payload={
                    "workspace_id": str(workspace_id),
                    "prospect_id": str(prospect_id),
                    "domain": doc.domain.value,
                    "source_type": doc.source_type.value,
                    "source_id": str(doc.source_id),
                    "source_revision": doc.source_revision,
                    "extracted_object_key": key,
                },
            )
            job_ids.append(job.id)
        await session.commit()
    await get_engine().dispose()
    for job_id in job_ids:
        print(job_id)
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--prospect-id", type=uuid.UUID, required=True)
    parser.add_argument("--sample", default="gulf-mutual")
    parser.add_argument("--workspace", default="ainsurtech-demo")
    args = parser.parse_args()
    sys.exit(asyncio.run(main(args.prospect_id, args.sample, args.workspace)))
