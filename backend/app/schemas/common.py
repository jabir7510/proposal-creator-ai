import base64
import uuid
from datetime import datetime
from typing import Any, ClassVar

from pydantic import BaseModel, ConfigDict, model_validator

from app.core.errors import AppError


class Schema(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class InputSchema(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    # PATCH semantics: omitted means unchanged; explicit null is only allowed for nullable fields.
    non_nullable: ClassVar[frozenset[str]] = frozenset()

    @model_validator(mode="before")
    @classmethod
    def _reject_nulls(cls, data: Any) -> Any:
        if isinstance(data, dict):
            nulls = sorted(k for k in cls.non_nullable if k in data and data[k] is None)
            if nulls:
                raise ValueError(f"{', '.join(nulls)} cannot be null")
        return data


class Page[T](BaseModel):
    items: list[T]
    next_cursor: str | None = None


def encode_cursor(created_at: datetime, row_id: uuid.UUID | int) -> str:
    return base64.urlsafe_b64encode(f"{created_at.isoformat()}|{row_id}".encode()).decode()


def decode_cursor(cursor: str) -> tuple[datetime, str]:
    try:
        raw = base64.urlsafe_b64decode(cursor.encode()).decode()
        created, row_id = raw.split("|", 1)
        created_at = datetime.fromisoformat(created)
    except (ValueError, UnicodeDecodeError) as exc:
        raise AppError("Invalid cursor", code="invalid_cursor") from exc
    if created_at.tzinfo is None:
        raise AppError("Invalid cursor", code="invalid_cursor")
    return created_at, row_id


def decode_uuid_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    created_at, row_id = decode_cursor(cursor)
    try:
        return created_at, uuid.UUID(row_id)
    except ValueError as exc:
        raise AppError("Invalid cursor", code="invalid_cursor") from exc


def decode_int_cursor(cursor: str) -> int:
    _, row_id = decode_cursor(cursor)
    if not row_id.isdigit():
        raise AppError("Invalid cursor", code="invalid_cursor")
    return int(row_id)
