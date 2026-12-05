#!/usr/bin/env python3
"""Queues re-indexing of every current document, web page and approved capability, for example
after changing the local embedding model. The ingestion worker does the work; running this twice
is safe and nothing is deleted.

    make reindex
"""

import asyncio

from app.db.session import get_engine, get_sessionmaker
from app.services.reindex import reindex_all


async def main() -> None:
    try:
        result = await reindex_all(get_sessionmaker())
    finally:
        await get_engine().dispose()
    if not result:
        print("No workspaces: nothing to re-index.")
    for slug, counts in result.items():
        print(f"{slug}: " + ", ".join(f"{k}={v}" for k, v in counts.items()))


if __name__ == "__main__":
    asyncio.run(main())
