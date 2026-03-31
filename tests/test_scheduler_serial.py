import threading
import time
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session, sessionmaker

from app.models import Base, Task
from app.repository import claim_next_todo_task
from app.scheduler import Scheduler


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


def test_claim_next_todo_uses_5000ms_busy_timeout_by_default():
    class DummyConnection:
        def __init__(self) -> None:
            self.commands: list[str] = []

        def exec_driver_sql(self, sql: str) -> None:
            self.commands.append(sql)

    class DummySession:
        def __init__(self) -> None:
            self.conn = DummyConnection()
            self.committed = False

        def connection(self) -> DummyConnection:
            return self.conn

        def scalar(self, _query) -> None:
            return None

        def commit(self) -> None:
            self.committed = True

        def rollback(self) -> None:  # pragma: no cover
            pass

    session = DummySession()

    claimed_id = claim_next_todo_task(session)

    assert claimed_id is None
    assert session.committed is True
    assert session.conn.commands[0] == "PRAGMA busy_timeout = 5000"
    assert session.conn.commands[1] == "BEGIN IMMEDIATE"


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


def test_claim_next_todo_returns_none_on_single_doing_unique_conflict(tmp_path, monkeypatch):
    engine, SessionLocal = _build_session_factory(tmp_path, "claim_unique_conflict.db")

    with SessionLocal() as session:
        session.add(Task(title="todo", prompt="p", runner="claude", status="todo", attempt=0))
        session.commit()

    with SessionLocal() as session:
        real_execute = session.execute

        def _execute_with_conflict(statement, params=None, *args, **kwargs):
            sql = str(statement)
            if "UPDATE tasks" in sql and "SET status = 'doing'" in sql:
                raise IntegrityError("stmt", params, Exception("uq_tasks_single_doing"))
            return real_execute(statement, params, *args, **kwargs)

        monkeypatch.setattr(session, "execute", _execute_with_conflict)

        claimed_id = claim_next_todo_task(session)

    assert claimed_id is None
    engine.dispose()


def test_scheduler_tick_does_not_start_second_doing(tmp_path):
    engine, SessionLocal = _build_session_factory(tmp_path, "scheduler_single_doing_gate.db")

    with SessionLocal() as session:
        first = Task(title="first", prompt="p1", runner="claude", status="todo", attempt=0)
        second = Task(title="second", prompt="p2", runner="codex", status="todo", attempt=0)
        session.add_all([first, second])
        session.commit()

    execute_calls = {"count": 0}

    def _no_execute(_session_factory, _spec):
        execute_calls["count"] += 1
        return 0

    scheduler = Scheduler(session_factory=SessionLocal, execute_fn=_no_execute)

    first_claimed = scheduler.tick()
    second_claimed = scheduler.tick()

    assert first_claimed is not None
    assert second_claimed is None
    assert execute_calls["count"] == 1

    with SessionLocal() as session:
        doing_tasks = session.scalars(select(Task).where(Task.status == "doing")).all()
        todo_tasks = session.scalars(select(Task).where(Task.status == "todo")).all()
        assert len(doing_tasks) == 1
        assert doing_tasks[0].attempt == 1
        assert len(todo_tasks) == 1

    engine.dispose()


def test_scheduler_tick_does_not_start_when_waiting_input_exists(tmp_path):
    engine, SessionLocal = _build_session_factory(tmp_path, "scheduler_waiting_input_gate.db")

    with SessionLocal() as session:
        session.add(Task(title="waiting", prompt="q", runner="claude", status="waiting_input", attempt=1))
        session.add(Task(title="todo", prompt="p", runner="codex", status="todo", attempt=0))
        session.commit()

    execute_calls = {"count": 0}

    def _no_execute(_session_factory, _spec):
        execute_calls["count"] += 1
        return 0

    scheduler = Scheduler(session_factory=SessionLocal, execute_fn=_no_execute)
    claimed = scheduler.tick()

    assert claimed is None
    assert execute_calls["count"] == 0

    with SessionLocal() as session:
        todo_tasks = session.scalars(select(Task).where(Task.status == "todo")).all()
        assert len(todo_tasks) == 1
        assert todo_tasks[0].attempt == 0

    engine.dispose()
