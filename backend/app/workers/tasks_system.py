from app.workers.base import JobContext, job_task


@job_task("ingestion.noop", queue="ingestion")
async def noop(ctx: JobContext, note: str = "") -> dict[str, object]:
    """Smoke-test task: proves outbox -> relay -> Celery -> job state end to end."""
    await ctx.progress(50, "noop")
    return {"note": note}
