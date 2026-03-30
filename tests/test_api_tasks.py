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
