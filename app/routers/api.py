from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db_session
from app.models import Task, TaskLog, TaskStatus
from app.schemas import (
    TaskCreateRequest,
    TaskListResponse,
    TaskLogResponse,
    TaskLogsListResponse,
    TaskResponse,
)

router = APIRouter(prefix="/api", tags=["tasks"])


def _to_task_response(task: Task) -> TaskResponse:
    return TaskResponse(
        id=task.id,
        title=task.title,
        prompt=task.prompt,
        runner=task.runner,
        status=task.status,
        progress_text=task.progress_text,
        attempt=task.attempt,
        max_attempts=task.max_attempts,
        error_reason=task.error_reason,
        heartbeat_at=task.heartbeat_at,
        created_at=task.created_at,
        started_at=task.started_at,
        finished_at=task.finished_at,
    )


@router.post("/tasks", response_model=TaskResponse, status_code=status.HTTP_201_CREATED)
def create_task(payload: TaskCreateRequest, db: Session = Depends(get_db_session)) -> TaskResponse:
    task = Task(
        title=payload.title,
        prompt=payload.prompt,
        runner=payload.runner,
        max_attempts=payload.max_attempts,
        status=TaskStatus.TODO.value,
        progress_text="Queued",
    )
    db.add(task)
    db.commit()
    db.refresh(task)
    return _to_task_response(task)


@router.get("/tasks", response_model=TaskListResponse)
def list_tasks(
    status_filter: str | None = Query(default=None, alias="status", pattern="^(todo|doing|blocked|done)$"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db_session),
) -> TaskListResponse:
    query = select(Task)
    count_query = select(Task.id)

    if status_filter is not None:
        query = query.where(Task.status == status_filter)
        count_query = count_query.where(Task.status == status_filter)

    total = len(db.scalars(count_query).all())

    offset = (page - 1) * page_size
    items = db.scalars(
        query.order_by(Task.created_at.desc(), Task.id.desc())
        .offset(offset)
        .limit(page_size)
    ).all()

    return TaskListResponse(
        items=[_to_task_response(task) for task in items],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.get("/tasks/{task_id}", response_model=TaskResponse)
def get_task(task_id: str, db: Session = Depends(get_db_session)) -> TaskResponse:
    task = db.get(Task, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="task_not_found")
    return _to_task_response(task)


@router.get("/tasks/{task_id}/logs", response_model=TaskLogsListResponse)
def get_task_logs(
    task_id: str,
    since_id: int = Query(default=0, ge=0),
    db: Session = Depends(get_db_session),
) -> TaskLogsListResponse:
    task = db.get(Task, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="task_not_found")

    logs = db.scalars(
        select(TaskLog)
        .where(TaskLog.task_id == task_id)
        .where(TaskLog.id > since_id)
        .order_by(TaskLog.id.asc())
        .limit(500)
    ).all()

    return TaskLogsListResponse(
        items=[
            TaskLogResponse(
                id=log.id,
                task_id=log.task_id,
                ts=log.ts,
                level=log.level,
                source=log.source,
                message=log.message,
            )
            for log in logs
        ]
    )


@router.post("/tasks/{task_id}/retry", response_model=TaskResponse)
def retry_task(task_id: str, db: Session = Depends(get_db_session)) -> TaskResponse:
    task = db.get(Task, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="task_not_found")

    if task.status != TaskStatus.BLOCKED.value:
        raise HTTPException(status_code=409, detail="task_not_blocked")

    if task.attempt >= task.max_attempts:
        task.error_reason = "retry_exhausted"
        db.commit()
        raise HTTPException(status_code=422, detail="retry_exhausted")

    task.status = TaskStatus.TODO.value
    task.error_reason = None
    task.progress_text = "Queued"
    task.started_at = None
    task.finished_at = None
    task.heartbeat_at = None
    db.commit()
    db.refresh(task)
    return _to_task_response(task)
