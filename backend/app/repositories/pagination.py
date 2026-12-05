"""Keyset pagination on (created_at, id), newest first. Callers fetch `limit + 1` rows."""

from typing import Any

from sqlalchemy import Select, tuple_

from app.schemas.common import decode_uuid_cursor, encode_cursor


def apply_keyset[T](stmt: Select[T], model: Any, cursor: str | None, limit: int) -> Select[T]:
    if cursor:
        created_at, row_id = decode_uuid_cursor(cursor)
        stmt = stmt.where(tuple_(model.created_at, model.id) < tuple_(created_at, row_id))
    return stmt.order_by(model.created_at.desc(), model.id.desc()).limit(limit + 1)


def split_page[R](rows: list[R], limit: int) -> tuple[list[R], str | None]:
    """Returns the page and the cursor for the next one (None on the last page)."""
    items = rows[:limit]
    if len(rows) <= limit:
        return items, None
    last = items[-1]
    return items, encode_cursor(last.created_at, last.id)  # type: ignore[attr-defined]
