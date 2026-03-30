from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db_session
from app.models import Task, TaskStatus

BASE_DIR = Path(__file__).resolve().parent.parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))

router = APIRouter(tags=["ui"])


@router.get("/tasks", response_class=HTMLResponse)
def tasks_list(
    request: Request,
    status_filter: str | None = Query(default=None, alias="status", pattern="^(todo|doing|blocked|done)$"),
    db: Session = Depends(get_db_session),
):
    query = select(Task)
    if status_filter is not None:
        query = query.where(Task.status == status_filter)

    tasks = db.scalars(query.order_by(Task.created_at.desc(), Task.id.desc())).all()
    return templates.TemplateResponse(
        request=request,
        name="tasks_list.html",
        context={
            "tasks": tasks,
            "status_filter": status_filter,
            "status_options": [
                TaskStatus.TODO.value,
                TaskStatus.DOING.value,
                TaskStatus.BLOCKED.value,
                TaskStatus.DONE.value,
            ],
        },
    )


@router.get("/tasks/new", response_class=HTMLResponse)
def task_new_form(request: Request):
    return templates.TemplateResponse(request=request, name="task_new.html", context={})


@router.post("/tasks/new")
async def task_new_submit(request: Request, db: Session = Depends(get_db_session)):
    form = await request.form()

    title = (form.get("title") or "").strip()
    prompt = (form.get("prompt") or "").strip()
    runner = (form.get("runner") or "claude").strip()
    max_attempts_raw = (form.get("max_attempts") or "3").strip()

    if not title or not prompt:
        raise HTTPException(status_code=422, detail="title_prompt_required")

    try:
        max_attempts = int(max_attempts_raw)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="invalid_max_attempts") from exc

    if max_attempts < 1 or max_attempts > 10:
        raise HTTPException(status_code=422, detail="invalid_max_attempts")

    task = Task(
        title=title,
        prompt=prompt,
        runner=runner,
        max_attempts=max_attempts,
        status=TaskStatus.TODO.value,
        progress_text="Queued",
    )
    db.add(task)
    db.commit()
    db.refresh(task)

    return RedirectResponse(url=f"/tasks/{task.id}", status_code=status.HTTP_303_SEE_OTHER)


@router.get("/tasks/{task_id}", response_class=HTMLResponse)
def task_detail(request: Request, task_id: str, db: Session = Depends(get_db_session)):
    task = db.get(Task, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="task_not_found")

    return templates.TemplateResponse(request=request, name="task_detail.html", context={"task": task})


@router.post("/tasks/{task_id}/retry")
def task_retry(task_id: str, db: Session = Depends(get_db_session)):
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

    return RedirectResponse(url=f"/tasks/{task_id}", status_code=status.HTTP_303_SEE_OTHER)
