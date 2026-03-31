from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db_session
from app.models import Task, TaskLog, TaskStatus

BASE_DIR = Path(__file__).resolve().parent.parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))

router = APIRouter(tags=["ui"])


@router.get("/tasks", response_class=HTMLResponse)
def tasks_list(
    request: Request,
    status_filter: str | None = Query(default=None, alias="status", pattern="^(todo|doing|waiting_input|blocked|done)$"),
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
                TaskStatus.WAITING_INPUT.value,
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
    task.input_requested_at = None
    task.input_answered_at = None
    task.pending_question = None
    task.pending_answer = None
    db.commit()

    return RedirectResponse(url=f"/tasks/{task_id}", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/tasks/{task_id}/answer")
async def task_answer(task_id: str, request: Request, db: Session = Depends(get_db_session)):
    task = db.get(Task, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="task_not_found")

    if task.status != TaskStatus.WAITING_INPUT.value:
        raise HTTPException(status_code=409, detail="task_not_waiting_input")

    form = await request.form()
    answer = (form.get("answer") or "").strip()
    if answer == "":
        raise HTTPException(status_code=422, detail="answer_required")

    answered_at = datetime.now(timezone.utc)
    question = task.pending_question or "(no question captured)"

    if task.runner == "claude":
        task.prompt = (
            f"{task.prompt}\n\n"
            f"Previous runner question: {question}\n"
            f"User answer: {answer}\n"
            "Continue from this context. If you need more user input, emit ORCH_INPUT_REQUEST:<question>."
        )
        task.status = TaskStatus.TODO.value
        task.progress_text = "Queued"
        task.started_at = None
        task.finished_at = None
        task.heartbeat_at = None
        task.pending_question = None
        task.pending_answer = None
        task.input_requested_at = None
        task.input_answered_at = answered_at
    else:
        task.pending_answer = answer
        task.input_answered_at = answered_at

    db.add(TaskLog(task_id=task.id, level="info", source="user", message=f"answered: {answer}"))
    db.commit()

    return RedirectResponse(url=f"/tasks/{task_id}", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/tasks/{task_id}/delete")
def task_delete(task_id: str, db: Session = Depends(get_db_session)):
    task = db.get(Task, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="task_not_found")

    if task.status in {TaskStatus.DOING.value, TaskStatus.WAITING_INPUT.value}:
        raise HTTPException(status_code=409, detail="task_active_cannot_delete")

    db.delete(task)
    db.commit()
    return RedirectResponse(url="/tasks", status_code=status.HTTP_303_SEE_OTHER)
