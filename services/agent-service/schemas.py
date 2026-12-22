"""HTTP contracts of the agent-service."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    thread_id: UUID | None = None  # omit to start a conversation


class ConfirmRequest(BaseModel):
    answer: Literal["yes", "no"]


class PendingAction(BaseModel):
    tool: str
    arguments: dict


class ChatResponse(BaseModel):
    thread_id: UUID
    reply: str | None  # None while a confirmation is pending
    route: Literal["agent", "agronomist"] | None
    pending: list[PendingAction] | None


class HistoryMessage(BaseModel):
    role: Literal["user", "assistant"]
    text: str


class History(BaseModel):
    thread_id: UUID
    messages: list[HistoryMessage]
    pending: list[PendingAction] | None
