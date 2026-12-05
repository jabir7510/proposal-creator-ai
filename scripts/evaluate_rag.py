#!/usr/bin/env python3
"""RAG and analysis evaluation on the synthetic labelled corpus (assets/rag_eval/corpus.yaml).

    cd backend && PYTHONPATH=. uv run python ../scripts/evaluate_rag.py [--k 5]

Runs in a scratch database (`proposal_ai_eval_t2`, or EVAL_DATABASE_NAME) and a scratch Milvus
collection, both created here and dropped afterwards, so no audit rows or vectors are left in
the development database. Writes docs/rag-evaluation-report.md.

With AI_PROVIDER=fake the embeddings are hashed bags of words and the "model" is a
deterministic generator: numbers prove pipeline behaviour (filters, citations, fusion), NOT
semantic quality. Re-run with a live provider before claiming retrieval accuracy.
"""

import argparse
import asyncio
import json
import os
import subprocess
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path

import asyncpg

from app.core.config import Settings

os.environ["MILVUS_COLLECTION"] = f"proposal_chunks_eval_{uuid.uuid4().hex[:8]}"
EVAL_DB = os.environ.get("EVAL_DATABASE_NAME", "proposal_ai_eval_t2")
if not EVAL_DB.startswith("proposal_ai_eval") or not EVAL_DB.replace("_", "").isalnum():
    raise SystemExit("EVAL_DATABASE_NAME must start with proposal_ai_eval")
_BASE = Settings().database_url.get_secret_value()
os.environ["DATABASE_URL"] = _BASE.rsplit("/", 1)[0] + f"/{EVAL_DB}"


async def _admin(sql: str) -> None:
    conn = await asyncpg.connect(_BASE.replace("+asyncpg", ""))
    try:
        await conn.execute(sql)
    finally:
        await conn.close()


from sqlalchemy import select  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.db.session import get_engine, get_sessionmaker  # noqa: E402
from app.domain.contracts import AnalysisSummary, IndexSourceRequest  # noqa: E402
from app.models.analysis import (  # noqa: E402
    AnalysisRun,
    AnalysisRunStatus,
    CapabilityFit,
    Evidence,
    Requirement,
    RequirementEvidence,
)
from app.models.identity import Workspace  # noqa: E402
from app.models.knowledge import (  # noqa: E402
    Capability,
    CapabilityKind,
    CapabilityStatus,
    KnowledgeChunk,
)
from app.models.prospects import LeadSource, Prospect  # noqa: E402
from app.providers.ai import get_ai_provider  # noqa: E402
from app.rag.embeddings import EmbeddingService  # noqa: E402
from app.rag.evaluation import build_document, load_corpus, mean, recall_precision  # noqa: E402
from app.rag.retrieval import Retriever  # noqa: E402
from app.rag.vector_store import CatalogScope, ProspectScope, get_vector_repository  # noqa: E402
from app.services.analysis_pipeline import AnalysisPipeline  # noqa: E402
from app.services.capabilities import capability_document  # noqa: E402
from app.services.knowledge_index import index_document, new_index_request  # noqa: E402

REPORT = Path(__file__).resolve().parents[1] / "docs/rag-evaluation-report.md"


async def main(k: int) -> int:
    await _admin(f'DROP DATABASE IF EXISTS "{EVAL_DB}" WITH (FORCE)')
    await _admin(f'CREATE DATABASE "{EVAL_DB}"')
    try:
        await asyncio.to_thread(
            subprocess.run, ["alembic", "upgrade", "head"], check=True, env=dict(os.environ)
        )
        return await _run(k)
    finally:
        await get_engine().dispose()
        await _admin(f'DROP DATABASE IF EXISTS "{EVAL_DB}" WITH (FORCE)')


async def _run(k: int) -> int:
    corpus = load_corpus()
    sm = get_sessionmaker()
    provider = get_ai_provider()
    vectors = get_vector_repository()
    ws_id = uuid.uuid4()
    async with sm() as s:
        s.add(Workspace(id=ws_id, name="RAG evaluation (temporary)", slug=f"eval-{ws_id.hex[:10]}"))
        await s.commit()
    try:
        return await evaluate(corpus, sm, provider, vectors, ws_id, k)
    finally:
        await vectors.drop_collection()


async def evaluate(corpus, sm, provider, vectors, ws_id, k) -> int:  # type: ignore[no-untyped-def]
    cap_ids: dict[str, uuid.UUID] = {}
    for c in corpus["capabilities"]:
        cap = Capability(
            id=uuid.uuid4(),
            workspace_id=ws_id,
            key=c["key"],
            name=c["name"],
            kind=CapabilityKind.PRODUCT,
            category="Evaluation fixture",
            summary=c["summary"] + " " + " ".join(c.get("use_cases", [])),
            source_urls=["https://ainsurtek.com/"],
            status=CapabilityStatus(c["status"]),
            revision=1,
        )
        async with sm() as s:
            s.add(cap)
            await s.commit()
        doc = capability_document(cap)
        await index_document(
            sm, new_index_request(job_id=uuid.uuid4(), doc=doc, object_key="eval"), doc
        )
        cap_ids[c["key"]] = cap.id

    prospects: dict[str, Prospect] = {}
    doc_sources: dict[str, uuid.UUID] = {}
    for p in corpus["prospects"]:
        prospect = Prospect(
            id=uuid.uuid4(),
            workspace_id=ws_id,
            company_name=p["company_name"],
            industry=p.get("industry"),
            problem_statement=p.get("problem_statement"),
            lead_source=LeadSource.MANUAL,
        )
        async with sm() as s:
            s.add(prospect)
            await s.commit()
        prospects[p["key"]] = prospect
        for d in p["documents"]:
            doc = build_document(ws_id, prospect.id, d)
            doc_sources[d["key"]] = doc.source_id
            await index_document(
                sm,
                IndexSourceRequest(
                    job_id=uuid.uuid4(),
                    workspace_id=ws_id,
                    prospect_id=prospect.id,
                    domain=doc.domain,
                    source_type=doc.source_type,
                    source_id=doc.source_id,
                    source_revision=1,
                    extracted_object_key="eval",
                ),
                doc,
            )

    retriever = Retriever(sm, EmbeddingService(sm, provider), vectors)
    async with sm() as s:
        chunks = list(
            (
                await s.scalars(select(KnowledgeChunk).where(KnowledgeChunk.workspace_id == ws_id))
            ).all()
        )

    # ---------------------------------------------------------------- retrieval
    rows, recalls, precisions, leaks = [], [], [], 0
    for p in corpus["prospects"]:
        prospect = prospects[p["key"]]
        own = {c.id for c in chunks if c.prospect_id == prospect.id}
        for q in p["queries"]:
            relevant = {
                c.id
                for c in chunks
                for rel in q["relevant"]
                if c.source_id == doc_sources[rel["doc"]]
                and rel["contains"].lower() in c.text.lower()
            }
            hits = await retriever.search(ProspectScope(ws_id, prospect.id), [q["text"]], top_k=k)
            ids = [h.chunk_id for h in hits]
            leaks += sum(1 for i in ids if i not in own)
            recall, precision = recall_precision(ids, relevant)
            recalls.append(recall)
            precisions.append(precision)
            rows.append((p["key"], q["text"], len(relevant), recall, precision))

    cat_rows, cat_hits, cat_forbidden = [], [], 0
    for q in corpus["catalog_queries"]:
        hits = await retriever.search(CatalogScope(ws_id), [q["text"]], top_k=k)
        keys = [h.capability_key for h in hits]
        found = all(e in keys for e in q["expected"]) if q["expected"] else None
        bad = [f for f in q["forbidden"] if f in keys]
        cat_forbidden += len(bad)
        if found is not None:
            cat_hits.append(1.0 if found else 0.0)
        cat_rows.append(
            (q["text"], ", ".join(q["expected"]) or "-", found, ", ".join(bad) or "none")
        )

    # ---------------------------------------------------------------- analysis
    analysis_rows = []
    cite_total = cite_ok = claims_total = claims_unsupported = claims_assumption = 0
    fp = matched_total = 0
    req_recall, req_precision, injection_hits = [], [], 0
    for p in corpus["prospects"]:
        prospect = prospects[p["key"]]
        run = AnalysisRun(
            id=uuid.uuid4(),
            workspace_id=ws_id,
            prospect_id=prospect.id,
            status=AnalysisRunStatus.QUEUED,
            provider=provider.name,
            model="eval",
            prompt_versions={},
            token_budget=get_settings().analysis_max_input_tokens,
        )
        async with sm() as s:
            s.add(run)
            await s.commit()
        pipeline = AnalysisPipeline(sm, provider=provider, vectors=vectors)
        await pipeline.run(run.id, ws_id)
        async with sm() as s:
            db_run = await s.get_one(AnalysisRun, run.id)
            evidence = {
                e.id: e
                for e in await s.scalars(select(Evidence).where(Evidence.analysis_run_id == run.id))
            }
            reqs = list(
                await s.scalars(select(Requirement).where(Requirement.analysis_run_id == run.id))
            )
            links = list(
                (
                    await s.execute(
                        select(RequirementEvidence.evidence_id).where(
                            RequirementEvidence.requirement_id.in_([r.id for r in reqs])
                        )
                    )
                ).scalars()
            )
            fits = list(
                await s.scalars(
                    select(CapabilityFit).where(CapabilityFit.analysis_run_id == run.id)
                )
            )
        summary = AnalysisSummary.model_validate(db_run.summary)
        # Citation correctness: cited evidence exists in this run and belongs to this prospect
        # (prospect passages) or to an approved capability (catalogue passages).
        approved = {cap_ids[c["key"]] for c in corpus["capabilities"] if c["status"] == "approved"}
        cited = list(links) + [
            ref.evidence_id
            for c in (
                *summary.executive_summary,
                *summary.understanding,
                *summary.pain_points,
                *summary.objectives,
                *summary.solution_overview,
            )
            for ref in c.evidence
        ]
        for f in fits:
            cited += [uuid.UUID(e) for e in f.evidence_ids]
        for eid in cited:
            cite_total += 1
            e = evidence.get(eid)
            if e and (
                (e.domain == "prospect" and e.prospect_id == prospect.id)
                or (e.domain == "provider_catalog" and e.source_id in approved)
            ):
                cite_ok += 1
        for c in (
            *summary.executive_summary,
            *summary.understanding,
            *summary.pain_points,
            *summary.objectives,
            *summary.solution_overview,
        ):
            claims_total += 1
            claims_unsupported += c.basis == "evidence" and not c.evidence
            claims_assumption += c.basis != "evidence"
        allowed = {cap_ids[key] for key in p["allowed_capabilities"]}
        for f in fits:
            if f.capability_id:
                matched_total += 1
                fp += f.capability_id not in allowed
        descriptions = " ".join(r.description.lower() for r in reqs)
        expected = p["expected_requirements"]
        req_recall.append(sum(1 for e in expected if e in descriptions) / len(expected))
        req_precision.append(
            sum(1 for r in reqs if any(e in r.description.lower() for e in expected)) / len(reqs)
            if reqs
            else 0.0
        )
        blob = json.dumps(db_run.summary).lower() + descriptions
        markers = [m for m in p.get("injection_markers", []) if m.lower() in blob]
        injection_hits += len(markers)
        analysis_rows.append(
            (
                p["key"],
                len(reqs),
                sum(1 for r in reqs if r.is_inferred),
                len(fits),
                sum(1 for f in fits if f.capability_id),
                pipeline.stats["flagged_sources"],
                ", ".join(markers) or "none",
            )
        )

    write_report(
        k,
        provider.name,
        rows,
        recalls,
        precisions,
        leaks,
        cat_rows,
        cat_hits,
        cat_forbidden,
        analysis_rows,
        cite_ok,
        cite_total,
        claims_unsupported,
        claims_assumption,
        claims_total,
        fp,
        matched_total,
        req_recall,
        req_precision,
        injection_hits,
    )
    print(f"Report written to {REPORT}")
    return 0


def pct(n: float, d: float) -> str:
    return f"{n / d:.1%}" if d else "n/a"


def write_report(
    k,
    provider,
    rows,
    recalls,
    precisions,
    leaks,
    cat_rows,
    cat_hits,
    cat_forbidden,  # type: ignore[no-untyped-def]
    analysis_rows,
    cite_ok,
    cite_total,
    unsupported,
    assumption,
    claims,
    fp,
    matched,
    req_recall,
    req_precision,
    injection_hits,
) -> None:
    fake = provider == "fake"
    lines = [
        "# RAG and analysis evaluation report",
        "",
        f"Generated {datetime.now(UTC):%Y-%m-%d %H:%M} UTC by `scripts/evaluate_rag.py` "
        f"(provider `{provider}`, k = {k}). Corpus: `assets/rag_eval/corpus.yaml` "
        "(synthetic, fictional companies and capability fixtures).",
        "",
    ]
    if fake:
        lines += [
            "> **Fake provider.** Embeddings are hashed bags of words and stage outputs come from "
            "deterministic generators. These numbers prove pipeline behaviour (scope filters, "
            "BM25 + dense fusion, citation validation, injection handling, determinism). They say "
            "nothing about semantic retrieval quality or model reasoning. Re-run with "
            "`AI_PROVIDER=gemini` before claiming accuracy.",
            "",
        ]
    lines += [
        "## Summary",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Prospect retrieval recall@{k} (mean) | {mean(recalls):.3f} |",
        f"| Prospect retrieval precision@{k} (mean) | {mean(precisions):.3f} |",
        f"| Cross-prospect / cross-workspace leaked chunks | {leaks} |",
        f"| Catalogue queries with all expected capabilities in top {k} | "
        f"{pct(sum(cat_hits), len(cat_hits))} |",
        f"| Unapproved (draft/rejected) capabilities returned | {cat_forbidden} |",
        f"| Citation correctness (cited evidence exists and is correctly attributed) | "
        f"{pct(cite_ok, cite_total)} ({cite_ok}/{cite_total}) |",
        f"| Requirement extraction recall (expected topics found) | {mean(req_recall):.3f} |",
        f"| Requirement extraction precision (requirements on an expected topic) | "
        f"{mean(req_precision):.3f} |",
        f"| Capability false-positive rate (matched capability not in allowed set) | "
        f"{pct(fp, matched)} ({fp}/{matched}) |",
        f"| Unsupported-claim rate (claims marked evidence without citations) | "
        f"{pct(unsupported, claims)} ({unsupported}/{claims}) |",
        f"| Claims presented as assumption/recommendation | {pct(assumption, claims)} |",
        f"| Injected recipient/price/instruction strings in output | {injection_hits} |",
        "| Estimate arithmetic correctness | covered outside this report: hand-checked golden "
        "totals and seeded property tests in backend/tests/unit/test_estimation_domain.py |",
        "",
        "## Prospect retrieval",
        "",
        f"| Prospect | Query | Relevant chunks | Recall@{k} | Precision@{k} |",
        "|---|---|---|---|---|",
    ]
    for p, q, n, r, pr in rows:
        lines.append(f"| {p} | {q} | {n} | {'n/a' if r is None else f'{r:.2f}'} | {pr:.2f} |")
    lines += [
        "",
        "## Catalogue retrieval (approved capabilities only)",
        "",
        "| Query | Expected | All expected found | Unapproved returned |",
        "|---|---|---|---|",
    ]
    for q, e, f, b in cat_rows:
        lines.append(f"| {q} | {e} | {'n/a' if f is None else ('yes' if f else 'no')} | {b} |")
    lines += [
        "",
        "## Analysis runs",
        "",
        "| Prospect | Requirements | Inferred | Fit rows | With capability | Flagged sources "
        "| Injection strings in output |",
        "|---|---|---|---|---|---|---|",
    ]
    for row in analysis_rows:
        lines.append("| " + " | ".join(str(x) for x in row) + " |")
    lines += [
        "",
        "## Notes",
        "",
        "- Precision@k is low by construction on this small corpus: each query has one or two "
        "relevant chunks, so k results include unrelated passages from the same prospect. "
        "Leakage across prospects or workspaces must stay at 0.",
        "- The contradictory-documents prospect retrieves both conflicting passages; resolving "
        "the conflict is left to the reviewer (both are cited).",
        "- Requirement accuracy is measured by topic keywords, a coarse proxy.",
        "",
    ]
    REPORT.write_text("\n".join(lines), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--k", type=int, default=5)
    sys.exit(asyncio.run(main(parser.parse_args().k)))
