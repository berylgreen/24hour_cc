import threading
import time
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from app.models import Base, Task
from app.repository import claim_next_todo_task


def _build_session_factory(tmp_path, name: str = "scheduler.db"):
    db_path = tmp_path / name
    engine = create_engine(
        f"sqlite+pysqlite:///{db_path}",
        future=True,
        connect_args={"check_same_thread": False, "timeout": 0.0},
    )
    Base.metadata.create_all(engine)
    return engine, sessionmaker(bind=engine, autocommit=False, autoflush=False, future=True)


def test_claim_next_todo_claims_earliest_and_increments_attempt(tmp_path):
    engine, SessionLocal = _build_session_factory(tmp_path, "claim_order.db")
    base_time = datetime.now(timezone.utc)

    with SessionLocal() as session:
        early = Task(
            title="early",
            prompt="p1",
            runner="claude",
            status="todo",
            created_at=base_time,
            attempt=0,
        )
        late = Task(
            title="late",
            prompt="p2",
            runner="codex",
            status="todo",
            created_at=base_time + timedelta(seconds=10),
            attempt=0,
        )
        session.add_all([early, late])
        session.commit()

    with SessionLocal() as session:
        claimed_id = claim_next_todo_task(session)
        assert claimed_id is not None

    with SessionLocal() as session:
        claimed = session.get(Task, claimed_id)
        remaining_todo = session.scalar(select(Task).where(Task.status == "todo"))

        assert claimed is not None
        assert claimed.title == "early"
        assert claimed.status == "doing"
        assert claimed.attempt == 1
        assert remaining_todo is not None
        assert remaining_todo.title == "late"

    engine.dispose()


def test_claim_next_todo_returns_none_when_no_todo(tmp_path):
    engine, SessionLocal = _build_session_factory(tmp_path, "claim_empty.db")

    with SessionLocal() as session:
        session.add(Task(title="done task", prompt="p", runner="claude", status="done", attempt=2))
        session.commit()

    with SessionLocal() as session:
        claimed_id = claim_next_todo_task(session)
        assert claimed_id is None

    engine.dispose()


def test_claim_next_todo_retries_after_locked_and_then_succeeds(tmp_path):
    engine, SessionLocal = _build_session_factory(tmp_path, "claim_retry_success.db")

    with SessionLocal() as session:
        todo = Task(title="retry-me", prompt="p", runner="claude", status="todo", attempt=0)
        session.add(todo)
        session.commit()
        task_id = todo.id

    locker_conn = engine.connect()
    locker_conn.exec_driver_sql("BEGIN IMMEDIATE")

    result: dict[str, str | None] = {"claimed_id": None}
    error: dict[str, Exception | None] = {"exc": None}

    def _claim_in_thread() -> None:
        try:
            with SessionLocal() as session:
                result["claimed_id"] = claim_next_todo_task(
                    session,
                    busy_timeout_ms=1,
                    max_lock_retries=3,
                    lock_retry_backoff_seconds=0.02,
                )
        except Exception as exc:  # pragma: no cover
            error["exc"] = exc

    t = threading.Thread(target=_claim_in_thread)
    t.start()
    time.sleep(0.035)
    locker_conn.commit()
    locker_conn.close()
    t.join(timeout=2)

    assert error["exc"] is None
    assert result["claimed_id"] == task_id

    with SessionLocal() as session:
        claimed = session.get(Task, task_id)
        assert claimed is not None
        assert claimed.status == "doing"
        assert claimed.attempt == 1

    engine.dispose()


def test_claim_next_todo_raises_when_database_stays_locked(tmp_path):
    engine, SessionLocal = _build_session_factory(tmp_path, "claim_retry_fail.db")

    with SessionLocal() as session:
        session.add(Task(title="locked", prompt="p", runner="claude", status="todo", attempt=0))
        session.commit()

    locker_conn = engine.connect()
    locker_conn.exec_driver_sql("BEGIN IMMEDIATE")

    try:
        with SessionLocal() as session:
            with pytest.raises(OperationalError, match="database is locked"):
                claim_next_todo_task(
                    session,
                    busy_timeout_ms=1,
                    max_lock_retries=3,
                    lock_retry_backoff_seconds=0.01,
                )
    finally:
        locker_conn.rollback()
        locker_conn.close()
        engine.dispose()
