"""AI analysis task (queue `analysis`): stages 1-4 for one analysis run."""

import uuid
from typing import Any

from pymilvus import MilvusException  # type: ignore[import-untyped]

from app.models.analysis import AnalysisRunStatus
from app.providers.ai.base import AIProviderError
from app.services.analysis_pipeline import (
    AnalysisError,
    AnalysisPipeline,
    is_last_attempt,
    mark_run,
)
from app.workers.base import JobContext, PermanentJobError, TransientJobError, job_task

ANALYSIS_TASK = "analysis.run"


async def _requeue_or_fail(ctx: JobContext, run_id: uuid.UUID, code: str) -> None:
    """The base task fails the job when retries are used up; the run must end with it."""
    final = await is_last_attempt(ctx.sessionmaker, ctx.job_id)
    status = AnalysisRunStatus.FAILED if final else AnalysisRunStatus.QUEUED
    await mark_run(ctx.sessionmaker, ctx.workspace_id, run_id, status, code)


@job_task(ANALYSIS_TASK, queue="analysis", soft_time_limit=900)
async def run_analysis(ctx: JobContext, analysis_run_id: str) -> dict[str, Any]:
    run_id = uuid.UUID(analysis_run_id)
    pipeline = AnalysisPipeline(ctx.sessionmaker, progress=ctx.progress)
    await ctx.progress(5, "retrieval")
    try:
        return await pipeline.run(run_id, ctx.workspace_id)
    except AnalysisError as exc:
        await mark_run(
            ctx.sessionmaker, ctx.workspace_id, run_id, AnalysisRunStatus.FAILED, exc.code
        )
        raise PermanentJobError(exc.code, exc.safe_message) from exc
    except AIProviderError as exc:
        if exc.retryable:
            await _requeue_or_fail(ctx, run_id, "ai_provider_unavailable")
            raise TransientJobError("ai_provider_unavailable") from exc
        await mark_run(
            ctx.sessionmaker,
            ctx.workspace_id,
            run_id,
            AnalysisRunStatus.FAILED,
            "invalid_model_output",
        )
        raise PermanentJobError(
            "invalid_model_output", "The AI output could not be validated"
        ) from exc
    except (MilvusException, ConnectionError, TimeoutError) as exc:
        await _requeue_or_fail(ctx, run_id, "vector_store_unavailable")
        raise TransientJobError("vector_store_unavailable") from exc
