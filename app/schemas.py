from datetime import datetime

from pydantic import BaseModel, Field


class ChatRequest(BaseModel):
    user_id: str = Field(..., min_length=1, max_length=200)
    prompt: str = Field(..., min_length=1, max_length=4000)


class ClearHistoryRequest(BaseModel):
    user_id: str = Field(..., min_length=1, max_length=200)


class Message(BaseModel):
    id: int
    question: str
    answer: str
    sql_query: str | None = None
    created_at: datetime


class ChatResponse(Message):
    user_id: str


class HistoryResponse(BaseModel):
    items: list[Message]
    next_cursor: int | None
    has_more: bool
