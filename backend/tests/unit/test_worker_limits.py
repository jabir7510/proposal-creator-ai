"""Every task's hard time limit is above its soft limit; otherwise Celery rejects retries."""

from app.workers.celery_app import celery_app


def test_hard_limit_exceeds_soft_limit_for_every_task() -> None:
    celery_app.loader.import_default_modules()
    default_hard = celery_app.conf.task_time_limit
    for name, task in celery_app.tasks.items():
        if name.startswith("celery."):
            continue
        soft = task.soft_time_limit
        hard = task.time_limit or default_hard
        if soft is not None:
            assert hard is not None and hard > soft, (name, soft, hard)
