from app.workers.celery_app import celery_app


@celery_app.task(name="ingestion.ping")
def ping() -> str:
    return "pong"
