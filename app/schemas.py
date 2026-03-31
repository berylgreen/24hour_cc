from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class TaskCreateRequest(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    prompt: str = Field(min_length=1, max_length=20000)
    runner: Literal["claude", "codex"]
    max_attempts: int = Field(default=3, ge=1, le=10)


class TaskResponse(BaseModel):
    id: str
    title: str
    prompt: str
    runner: str
    status: str
    progress_text: str
    attempt: int
    max_attempts: int
    error_reason: str | None
    heartbeat_at: datetime | None
    input_requested_at: datetime | None
    input_answered_at: datetime | None
    pending_question: str | None
    pending_answer: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class TaskAnswerRequest(BaseModel):
    answer: str = Field(min_length=1, max_length=5000)


class TaskListResponse(BaseModel):
    items: list[TaskResponse]
    total: int
    page: int
    page_size: int


class TaskLogResponse(BaseModel):
    id: int
    task_id: str
    ts: datetime
    level: str
    source: str
    message: str


class TaskLogsListResponse(BaseModel):
    items: list[TaskLogResponse]
