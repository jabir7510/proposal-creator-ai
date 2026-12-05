"""Run with `python -m app.workers.outbox_relay` (Compose service `outbox-relay`)."""

import asyncio

from app.core.config import get_settings
from app.db.session import get_sessionmaker
from app.observability.logging import configure_logging
from app.services.outbox import run_relay

if __name__ == "__main__":
    configure_logging(get_settings().log_level)
    asyncio.run(run_relay(get_sessionmaker()))
