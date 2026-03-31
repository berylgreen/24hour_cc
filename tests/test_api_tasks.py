from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.db import get_db_session
from app.main import app
from app.models import Base, Task, TaskLog


@pytest.fixture
def session_factory() -> sessionmaker[Session]:
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False, future=True)
    try:
        yield SessionLocal
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


@pytest.fixture
def client(session_factory: sessionmaker[Session]) -> TestClient:
    def _override_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db_session] = _override_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def _insert_task(
    session_factory: sessionmaker[Session],
    *,
    title: str,
    prompt: str = "prompt",
    status: str = "todo",
    created_at: datetime | None = None,
    started_at: datetime | None = None,
    finished_at: datetime | None = None,
    heartbeat_at: datetime | None = None,
    input_requested_at: datetime | None = None,
    input_answered_at: datetime | None = None,
    pending_question: str | None = None,
    pending_answer: str | None = None,
    attempt: int = 0,
    max_attempts: int = 3,
    error_reason: str | None = None,
) -> Task:
    with session_factory() as session:
        task = Task(
            title=title,
            prompt=prompt,
            runner="claude",
            status=status,
            attempt=attempt,
            max_attempts=max_attempts,
            error_reason=error_reason,
            created_at=created_at or datetime.now(timezone.utc),
            started_at=started_at,
            finished_at=finished_at,
            heartbeat_at=heartbeat_at,
            input_requested_at=input_requested_at,
            input_answered_at=input_answered_at,
            pending_question=pending_question,
            pending_answer=pending_answer,
        )
        session.add(task)
        session.commit()
        session.refresh(task)
        return task


def test_create_task_success(client: TestClient):
    response = client.post(
        "/api/tasks",
        json={"title": "Run check", "prompt": "do work", "runner": "claude", "max_attempts": 3},
    )

    assert response.status_code == 201
    payload = response.json()
    assert payload["title"] == "Run check"
    assert payload["prompt"] == "do work"
    assert payload["runner"] == "claude"
    assert payload["status"] == "todo"
    assert payload["attempt"] == 0
    assert payload["max_attempts"] == 3


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("max_attempts", 0),
        ("max_attempts", 11),
        ("title", "x" * 201),
        ("prompt", "x" * 20001),
    ],
)
def test_create_task_validation_bounds(client: TestClient, field: str, value):
    payload = {"title": "t", "prompt": "p", "runner": "claude", "max_attempts": 3}
    payload[field] = value

    response = client.post("/api/tasks", json=payload)

    assert response.status_code == 422


def test_list_tasks_default_created_at_desc_and_paging(client: TestClient, session_factory: sessionmaker[Session]):
    now = datetime.now(timezone.utc)
    first = _insert_task(session_factory, title="first", created_at=now)
    second = _insert_task(session_factory, title="second", created_at=now + timedelta(seconds=1))
    third = _insert_task(session_factory, title="third", created_at=now + timedelta(seconds=2))

    response = client.get("/api/tasks")

    assert response.status_code == 200
    data = response.json()
    assert [item["id"] for item in data["items"]] == [third.id, second.id, first.id]
    assert data["total"] == 3
    assert data["page"] == 1
    assert data["page_size"] == 20

    page_two = client.get("/api/tasks", params={"page": 2, "page_size": 2})
    assert page_two.status_code == 200
    assert [item["id"] for item in page_two.json()["items"]] == [first.id]

    page_three = client.get("/api/tasks", params={"page": 3, "page_size": 2})
    assert page_three.status_code == 200
    assert page_three.json()["items"] == []


def test_list_tasks_status_filter_and_page_bounds(client: TestClient, session_factory: sessionmaker[Session]):
    _insert_task(session_factory, title="todo-task", status="todo")
    blocked = _insert_task(session_factory, title="blocked-task", status="blocked")

    response = client.get("/api/tasks", params={"status": "blocked"})
    assert response.status_code == 200
    body = response.json()
    assert len(body["items"]) == 1
    assert body["items"][0]["id"] == blocked.id

    assert client.get("/api/tasks", params={"page": 0}).status_code == 422
    assert client.get("/api/tasks", params={"page_size": 0}).status_code == 422
    assert client.get("/api/tasks", params={"page_size": 101}).status_code == 422


def test_get_task_by_id_and_not_found(client: TestClient, session_factory: sessionmaker[Session]):
    task = _insert_task(session_factory, title="single")

    found = client.get(f"/api/tasks/{task.id}")
    assert found.status_code == 200
    assert found.json()["id"] == task.id

    missing = client.get("/api/tasks/9aa8f670-5d5f-4eea-a57f-8155e8f38323")
    assert missing.status_code == 404


def test_get_task_logs_since_id_order_and_limit(client: TestClient, session_factory: sessionmaker[Session]):
    task = _insert_task(session_factory, title="with-logs")

    with session_factory() as session:
        session.add_all(
            [
                TaskLog(task_id=task.id, level="info", source="runner", message=f"log-{i}")
                for i in range(1, 601)
            ]
        )
        session.commit()

    response = client.get(f"/api/tasks/{task.id}/logs")
    assert response.status_code == 200
    logs = response.json()["items"]
    assert len(logs) == 500
    assert logs[0]["id"] < logs[-1]["id"]

    since = client.get(f"/api/tasks/{task.id}/logs", params={"since_id": logs[-1]["id"] - 2})
    assert since.status_code == 200
    since_logs = since.json()["items"]
    assert since_logs[0]["id"] == logs[-1]["id"] - 1
    assert all(since_logs[i]["id"] < since_logs[i + 1]["id"] for i in range(len(since_logs) - 1))


def test_retry_task_success(client: TestClient, session_factory: sessionmaker[Session]):
    task = _insert_task(
        session_factory,
        title="retry-me",
        status="blocked",
        attempt=1,
        max_attempts=3,
        error_reason="timeout",
    )

    response = client.post(f"/api/tasks/{task.id}/retry")

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "todo"
    assert payload["error_reason"] is None
    assert payload["progress_text"] == "Queued"


def test_retry_task_conflict_for_non_blocked_status(client: TestClient, session_factory: sessionmaker[Session]):
    task = _insert_task(session_factory, title="not-blocked", status="done", attempt=1, max_attempts=3)

    response = client.post(f"/api/tasks/{task.id}/retry")

    assert response.status_code == 409


def test_retry_task_exhausted_marks_reason(client: TestClient, session_factory: sessionmaker[Session]):
    task = _insert_task(
        session_factory,
        title="exhausted",
        status="blocked",
        attempt=3,
        max_attempts=3,
        error_reason="timeout",
    )

    response = client.post(f"/api/tasks/{task.id}/retry")

    assert response.status_code == 422

    with session_factory() as session:
        refreshed = session.get(Task, task.id)
        assert refreshed is not None
        assert refreshed.error_reason == "retry_exhausted"


def test_get_task_includes_waiting_input_fields(client: TestClient, session_factory: sessionmaker[Session]):
    now = datetime.now(timezone.utc)
    task = _insert_task(
        session_factory,
        title="needs-answer",
        status="waiting_input",
        pending_question="confirm deploy?",
        pending_answer=None,
        input_requested_at=now,
        input_answered_at=None,
    )

    response = client.get(f"/api/tasks/{task.id}")

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "waiting_input"
    assert payload["pending_question"] == "confirm deploy?"
    assert payload["pending_answer"] is None
    assert payload["input_requested_at"] is not None
    assert payload["input_answered_at"] is None


def test_answer_task_accepts_answer_for_waiting_input(client: TestClient, session_factory: sessionmaker[Session]):
    task = _insert_task(
        session_factory,
        title="needs-answer",
        status="waiting_input",
        pending_question="What next?",
        pending_answer=None,
    )

    response = client.post(f"/api/tasks/{task.id}/answer", json={"answer": "continue"})

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "todo"
    assert payload["pending_answer"] is None
    assert payload["pending_question"] is None
    assert payload["input_answered_at"] is not None

    with session_factory() as session:
        refreshed = session.get(Task, task.id)
        assert refreshed is not None
        assert refreshed.status == "todo"
        assert refreshed.pending_answer is None
        assert refreshed.pending_question is None
        assert refreshed.input_answered_at is not None
        assert "User answer: continue" in refreshed.prompt


def test_answer_task_rejects_non_waiting_status(client: TestClient, session_factory: sessionmaker[Session]):
    task = _insert_task(session_factory, title="done-task", status="done")

    response = client.post(f"/api/tasks/{task.id}/answer", json={"answer": "x"})

    assert response.status_code == 409


def test_answer_task_requires_non_empty_answer(client: TestClient, session_factory: sessionmaker[Session]):
    task = _insert_task(session_factory, title="needs-answer", status="waiting_input")

    response = client.post(f"/api/tasks/{task.id}/answer", json={"answer": ""})

    assert response.status_code == 422


def test_delete_task_success(client: TestClient, session_factory: sessionmaker[Session]):
    task = _insert_task(session_factory, title="to-delete", status="done")

    response = client.delete(f"/api/tasks/{task.id}")

    assert response.status_code == 204
    assert client.get(f"/api/tasks/{task.id}").status_code == 404


def test_delete_task_not_found(client: TestClient):
    response = client.delete("/api/tasks/9aa8f670-5d5f-4eea-a57f-8155e8f38323")

    assert response.status_code == 404


def test_delete_task_conflict_for_active_status(client: TestClient, session_factory: sessionmaker[Session]):
    doing_task = _insert_task(session_factory, title="doing-task", status="doing")
    waiting_task = _insert_task(session_factory, title="waiting-task", status="waiting_input")

    assert client.delete(f"/api/tasks/{doing_task.id}").status_code == 409
    assert client.delete(f"/api/tasks/{waiting_task.id}").status_code == 409


def test_ui_delete_action_removes_task_and_redirects_to_list(client: TestClient, session_factory: sessionmaker[Session]):
    task = _insert_task(session_factory, title="delete-ui", status="done")

    response = client.post(f"/tasks/{task.id}/delete", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == "/tasks"
    assert client.get(f"/api/tasks/{task.id}").status_code == 404


def test_ui_delete_action_conflict_for_active_status(client: TestClient, session_factory: sessionmaker[Session]):
    task = _insert_task(session_factory, title="delete-active", status="doing")

    response = client.post(f"/tasks/{task.id}/delete", follow_redirects=False)

    assert response.status_code == 409


def test_ui_delete_button_visibility_by_status(client: TestClient, session_factory: sessionmaker[Session]):
    todo = _insert_task(session_factory, title="todo-del", status="todo")
    blocked = _insert_task(session_factory, title="blocked-del", status="blocked")
    done = _insert_task(session_factory, title="done-del", status="done")
    _insert_task(session_factory, title="doing-del", status="doing")
    waiting = _insert_task(session_factory, title="waiting-del", status="waiting_input")

    tasks_page = client.get("/tasks")
    assert tasks_page.status_code == 200
    assert f"/tasks/{todo.id}/delete" in tasks_page.text
    assert f"/tasks/{blocked.id}/delete" in tasks_page.text
    assert f"/tasks/{done.id}/delete" in tasks_page.text
    assert f"/tasks/{waiting.id}/delete" not in tasks_page.text

    detail_done = client.get(f"/tasks/{done.id}")
    assert f"/tasks/{done.id}/delete" in detail_done.text

    detail_waiting = client.get(f"/tasks/{waiting.id}")
    assert f"/tasks/{waiting.id}/delete" not in detail_waiting.text


def test_ui_tasks_list_renders_required_spec_columns_and_supports_status_filter(
    client: TestClient, session_factory: sessionmaker[Session]
):
    _insert_task(session_factory, title="todo-task", status="todo")
    _insert_task(session_factory, title="blocked-task", status="blocked")

    all_page = client.get("/tasks")
    assert all_page.status_code == 200
    assert "text/html" in all_page.headers["content-type"]
    assert "todo-task" in all_page.text
    assert "blocked-task" in all_page.text
    for heading in ["ID", "Title", "Runner", "Status", "Progress", "Created At", "Actions"]:
        assert f"<th>{heading}</th>" in all_page.text

    blocked_page = client.get("/tasks", params={"status": "blocked"})
    assert blocked_page.status_code == 200
    assert "blocked-task" in blocked_page.text
    assert "todo-task" not in blocked_page.text


def test_ui_new_task_form_creates_task_and_redirects_to_detail(client: TestClient):
    response = client.post(
        "/tasks/new",
        data={"title": "Form Task", "prompt": "Do work", "runner": "claude", "max_attempts": "3"},
        follow_redirects=False,
    )

    assert response.status_code == 303
    location = response.headers["location"]
    assert location.startswith("/tasks/")

    detail = client.get(location)
    assert detail.status_code == 200
    assert "Form Task" in detail.text


def test_ui_task_detail_contains_timeline_and_log_polling_endpoint(
    client: TestClient, session_factory: sessionmaker[Session]
):
    now = datetime.now(timezone.utc)
    task = _insert_task(
        session_factory,
        title="detail-task",
        status="doing",
        created_at=now - timedelta(minutes=2),
        started_at=now - timedelta(minutes=1),
        finished_at=now,
    )

    response = client.get(f"/tasks/{task.id}")

    assert response.status_code == 200
    assert "detail-task" in response.text
    assert "Status Timeline" in response.text
    assert "created_at:" in response.text
    assert "started_at:" in response.text
    assert "finished_at:" in response.text
    assert f"/api/tasks/{task.id}/logs" in response.text
    assert f"/api/tasks/{task.id}" in response.text
    assert "setInterval" in response.text


def test_ui_task_detail_shows_waiting_input_panel(client: TestClient, session_factory: sessionmaker[Session]):
    task = _insert_task(
        session_factory,
        title="waiting-ui",
        status="waiting_input",
        pending_question="Please choose",
    )

    response = client.get(f"/tasks/{task.id}")

    assert response.status_code == 200
    assert "Waiting for Your Input" in response.text
    assert "Please choose" in response.text
    assert f"/tasks/{task.id}/answer" in response.text


def test_ui_answer_action_sets_pending_answer(client: TestClient, session_factory: sessionmaker[Session]):
    task = _insert_task(
        session_factory,
        title="waiting-ui",
        status="waiting_input",
        pending_question="Please choose",
    )

    response = client.post(
        f"/tasks/{task.id}/answer",
        data={"answer": "continue"},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"] == f"/tasks/{task.id}"

    with session_factory() as session:
        refreshed = session.get(Task, task.id)
        assert refreshed is not None
        assert refreshed.status == "todo"
        assert refreshed.pending_answer is None
        assert refreshed.pending_question is None
        assert refreshed.input_answered_at is not None
        assert "User answer: continue" in refreshed.prompt


def test_ui_retry_action_requeues_blocked_task(client: TestClient, session_factory: sessionmaker[Session]):
    task = _insert_task(session_factory, title="retry-ui", status="blocked", attempt=1, max_attempts=3)

    response = client.post(f"/tasks/{task.id}/retry", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == f"/tasks/{task.id}"

    detail = client.get(f"/tasks/{task.id}")
    assert "todo" in detail.text

    api = client.get(f"/api/tasks/{task.id}")
    assert api.status_code == 200
    assert api.json()["status"] == "todo"


def test_healthz_returns_required_runtime_metrics(client: TestClient, session_factory: sessionmaker[Session]):
    now = datetime.now(timezone.utc)
    _insert_task(
        session_factory,
        title="stale",
        status="doing",
        attempt=1,
        created_at=now - timedelta(seconds=120),
        started_at=now - timedelta(seconds=120),
    )

    response = client.get("/healthz")

    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["db_ok"] is True
    assert isinstance(body["doing_count"], int)
    assert isinstance(body["stale_doing_count"], int)
    assert body["doing_count"] >= 1
    assert body["stale_doing_count"] >= 1
    assert isinstance(body["config"], dict)
    assert body["config"]["stale_doing_sec"] == 60
    assert body["config"]["task_timeout_sec"] == 7200
