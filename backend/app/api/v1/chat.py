import uuid
from typing import Annotated

from fastapi import APIRouter, Header, Request
from pydantic import BaseModel, Field

from app.api.deps import LimiterDep, SessionDep, SettingsDep
from app.models.prospects import ConversationStatus
from app.services import chat_intake
from app.services.rate_limit import enforce

router = APIRouter(prefix="/chat", tags=["chat intake"])


class ChatMessageIn(BaseModel):
    message: str = Field(min_length=1, max_length=2000)


class ChatReplyOut(BaseModel):
    session_id: uuid.UUID
    status: ConversationStatus
    question: str | None
    error: str | None = None
    session_token: str | None = None


def _client(request: Request) -> str:
    return request.client.host if request.client else "unknown"


@router.post("/sessions", response_model=ChatReplyOut, status_code=201)
async def start_session(
    request: Request, session: SessionDep, settings: SettingsDep, limiter: LimiterDep
) -> ChatReplyOut:
    """Public endpoint: starts an anonymous intake conversation."""
    await enforce(limiter, f"chat:start:{_client(request)}", limit=10, window_seconds=3600)
    reply = await chat_intake.start(session, settings)
    return ChatReplyOut(**vars(reply))


@router.post("/sessions/{session_id}/messages", response_model=ChatReplyOut)
async def send_message(
    session_id: uuid.UUID,
    body: ChatMessageIn,
    request: Request,
    session: SessionDep,
    limiter: LimiterDep,
    x_chat_token: Annotated[str, Header(max_length=100)],
) -> ChatReplyOut:
    await enforce(limiter, f"chat:msg:{_client(request)}", limit=120, window_seconds=3600)
    reply = await chat_intake.answer(session, session_id, x_chat_token, body.message)
    return ChatReplyOut(**vars(reply))
