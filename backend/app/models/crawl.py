"""Website crawl results (phase 3). A crawl is a `jobs` row (job_type `website_crawl`); each
fetched or skipped URL is one `crawl_pages` row with its provenance."""

import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    BigInteger,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.models.mixins import CreatedAt, UUIDPrimaryKey, enum_column


class CrawlPageStatus(StrEnum):
    FETCHED = "fetched"  # HTML extracted and queued for indexing
    UNCHANGED = "unchanged"  # same content hash as the last crawl: not re-indexed
    SKIPPED = "skipped"  # robots.txt, not HTML, too large, empty
    BLOCKED = "blocked"  # SSRF policy (private address, other host, port, scheme)
    FAILED = "failed"  # network error or HTTP error status


class CrawlPage(UUIDPrimaryKey, CreatedAt, Base):
    __tablename__ = "crawl_pages"
    __table_args__ = (
        UniqueConstraint("workspace_id", "id"),
        ForeignKeyConstraint(
            ["workspace_id", "prospect_id"],
            ["prospects.workspace_id", "prospects.id"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "job_id"], ["jobs.workspace_id", "jobs.id"], ondelete="CASCADE"
        ),
        UniqueConstraint("job_id", "url"),  # one row per URL per crawl; retries upsert
        Index(None, "workspace_id", "prospect_id", "created_at", "id"),
        Index(None, "workspace_id", "job_id", "created_at", "id"),
        Index(None, "workspace_id", "prospect_id", "final_url", "fetched_at"),
    )

    workspace_id: Mapped[uuid.UUID]
    prospect_id: Mapped[uuid.UUID]
    job_id: Mapped[uuid.UUID]
    url: Mapped[str] = mapped_column(String(2048))
    final_url: Mapped[str | None] = mapped_column(String(2048))
    depth: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[CrawlPageStatus] = mapped_column(enum_column(CrawlPageStatus, "crawl_status"))
    http_status: Mapped[int | None] = mapped_column(Integer)
    content_type: Mapped[str | None] = mapped_column(String(120))
    title: Mapped[str | None] = mapped_column(String(300))
    content_hash: Mapped[str | None] = mapped_column(String(64))
    byte_size: Mapped[int | None] = mapped_column(BigInteger)
    extracted_object_key: Mapped[str | None] = mapped_column(String(1024))
    error_code: Mapped[str | None] = mapped_column(String(60))
    fetched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
