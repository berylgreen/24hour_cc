from __future__ import annotations

from datetime import datetime, timedelta, timezone
import importlib

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

import app.scheduler as scheduler_module
from app.config import settings
from app.models import Base, Task, TaskLog
from app.scheduler import (
    Scheduler,
    cleanup_task_logs,
    mark_expired_waiting_input_as_blocked,
    mark_stale_doing_as_blocked,
)


class _FakeClock:
    def __init__(self, start: float = 0.0) -> None:
        self.value = start

    def monotonic(self) -> float:
        return self.value

    def advance(self, delta: float) -> None:
        self.value += delta


class _ExecuteSpy:
    def __init__(self) -> None:
        self.calls = 0

    def __call__(self, *_args, **_kwargs) -> int:
        self.calls += 1
        return 0


def _build_session_factory(tmp_path, name: str = "recovery.db"):
    db_path = tmp_path / name
    engine = create_engine(
        f"sqlite+pysqlite:///{db_path}",
        future=True,
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    return engine, sessionmaker(bind=engine, autocommit=False, autoflush=False, future=True)


def _insert_task(SessionLocal, **kwargs) -> str:
    with SessionLocal() as session:
        task = Task(
            title=kwargs.get("title", "t"),
            prompt=kwargs.get("prompt", "p"),
            runner=kwargs.get("runner", "claude"),
            status=kwargs.get("status", "todo"),
            attempt=kwargs.get("attempt", 0),
            created_at=kwargs.get("created_at", datetime.now(timezone.utc)),
            started_at=kwargs.get("started_at"),
            heartbeat_at=kwargs.get("heartbeat_at"),
        )
        session.add(task)
        session.commit()
        return task.id


def test_mark_stale_doing_as_blocked_uses_coalesce_heartbeat_and_started_at(tmp_path):
    engine, SessionLocal = _build_session_factory(tmp_path, "recovery_stale.db")
    now = datetime.now(timezone.utc)

    stale_id = _insert_task(
        SessionLocal,
        status="doing",
        attempt=1,
        started_at=now - timedelta(seconds=80),
        heartbeat_at=None,
    )

    with SessionLocal() as session:
        changed = mark_stale_doing_as_blocked(session, stale_doing_sec=30, now=now)
    assert changed == 1

    with SessionLocal() as session:
        stale_task = session.get(Task, stale_id)
        assert stale_task is not None
        assert stale_task.status == "blocked"
        assert stale_task.error_reason == "worker_interrupted"

    fresh_by_heartbeat_id = _insert_task(
        SessionLocal,
        status="doing",
        attempt=1,
        started_at=now - timedelta(seconds=120),
        heartbeat_at=now - timedelta(seconds=5),
    )

    with SessionLocal() as session:
        changed = mark_stale_doing_as_blocked(session, stale_doing_sec=30, now=now)
    assert changed == 0

    with SessionLocal() as session:
        fresh_task = session.get(Task, fresh_by_heartbeat_id)
        assert fresh_task is not None
        assert fresh_task.status == "doing"

    engine.dispose()


def test_mark_stale_doing_does_not_block_waiting_input(tmp_path):
    engine, SessionLocal = _build_session_factory(tmp_path, "recovery_waiting_not_stale_doing.db")
    now = datetime.now(timezone.utc)

    waiting_id = _insert_task(
        SessionLocal,
        status="waiting_input",
        attempt=1,
        started_at=now - timedelta(seconds=300),
        heartbeat_at=now - timedelta(seconds=300),
    )

    with SessionLocal() as session:
        changed = mark_stale_doing_as_blocked(session, stale_doing_sec=30, now=now)
    assert changed == 0

    with SessionLocal() as session:
        waiting_task = session.get(Task, waiting_id)
        assert waiting_task is not None
        assert waiting_task.status == "waiting_input"

    engine.dispose()


def test_mark_expired_waiting_input_as_blocked_by_input_requested_at(tmp_path):
    engine, SessionLocal = _build_session_factory(tmp_path, "recovery_waiting_input_timeout.db")
    now = datetime.now(timezone.utc)

    waiting_id = _insert_task(
        SessionLocal,
        status="waiting_input",
        attempt=1,
        started_at=now - timedelta(seconds=600),
        heartbeat_at=now - timedelta(seconds=600),
    )

    with SessionLocal() as session:
        task = session.get(Task, waiting_id)
        assert task is not None
        task.input_requested_at = now - timedelta(seconds=700)
        session.commit()

    with SessionLocal() as session:
        changed = mark_expired_waiting_input_as_blocked(session, input_wait_timeout_sec=600, now=now)
    assert changed == 1

    with SessionLocal() as session:
        task = session.get(Task, waiting_id)
        assert task is not None
        assert task.status == "blocked"
        assert task.error_reason == "input_timeout"

    engine.dispose()


def test_scheduler_applies_startup_grace_before_stale_sweep(tmp_path):
    engine, SessionLocal = _build_session_factory(tmp_path, "recovery_grace.db")
    now = datetime.now(timezone.utc)
    stale_id = _insert_task(
        SessionLocal,
        status="doing",
        attempt=1,
        started_at=now - timedelta(seconds=120),
        heartbeat_at=None,
    )

    clock = _FakeClock(start=0.0)
    execute_spy = _ExecuteSpy()
    scheduler = Scheduler(
        session_factory=SessionLocal,
        execute_fn=execute_spy,
        stale_doing_sec=30,
        startup_grace_sec=15,
        monotonic_fn=clock.monotonic,
        now_fn=lambda: now,
    )

    scheduler.tick()

    with SessionLocal() as session:
        task = session.get(Task, stale_id)
        assert task is not None
        assert task.status == "doing"

    clock.advance(16.0)
    scheduler.tick()

    with SessionLocal() as session:
        task = session.get(Task, stale_id)
        assert task is not None
        assert task.status == "blocked"
        assert task.error_reason == "worker_interrupted"

    assert execute_spy.calls == 0
    engine.dispose()


def test_scheduler_single_doing_gate_skips_claim_and_execute(tmp_path):
    engine, SessionLocal = _build_session_factory(tmp_path, "recovery_single_doing_gate.db")
    now = datetime.now(timezone.utc)

    _insert_task(
        SessionLocal,
        title="already-doing",
        status="doing",
        attempt=1,
        started_at=now - timedelta(seconds=5),
        heartbeat_at=now - timedelta(seconds=1),
    )
    todo_id = _insert_task(SessionLocal, title="todo", status="todo", attempt=0)

    execute_spy = _ExecuteSpy()
    scheduler = Scheduler(session_factory=SessionLocal, execute_fn=execute_spy)

    scheduler.tick()

    with SessionLocal() as session:
        todo_task = session.get(Task, todo_id)
        assert todo_task is not None
        assert todo_task.status == "todo"
        assert todo_task.attempt == 0

    assert execute_spy.calls == 0
    engine.dispose()


def test_scheduler_waiting_input_gate_skips_claim_and_execute(tmp_path):
    engine, SessionLocal = _build_session_factory(tmp_path, "recovery_waiting_input_gate.db")

    _insert_task(
        SessionLocal,
        title="already-waiting",
        status="waiting_input",
        attempt=1,
    )
    todo_id = _insert_task(SessionLocal, title="todo", status="todo", attempt=0)

    execute_spy = _ExecuteSpy()
    scheduler = Scheduler(session_factory=SessionLocal, execute_fn=execute_spy)

    scheduler.tick()

    with SessionLocal() as session:
        todo_task = session.get(Task, todo_id)
        assert todo_task is not None
        assert todo_task.status == "todo"
        assert todo_task.attempt == 0

    assert execute_spy.calls == 0
    engine.dispose()


def test_scheduler_logs_stale_recovery_summary_with_changed_count(monkeypatch, tmp_path):
    engine, SessionLocal = _build_session_factory(tmp_path, "recovery_logging.db")
    now = datetime.now(timezone.utc)

    _insert_task(
        SessionLocal,
        status="doing",
        attempt=1,
        started_at=now - timedelta(seconds=120),
        heartbeat_at=None,
    )

    log_messages = []

    class _LoggerSpy:
        def info(self, msg, *args):
            log_messages.append(msg % args if args else msg)

    monkeypatch.setattr(scheduler_module, "logger", _LoggerSpy())

    scheduler = Scheduler(
        session_factory=SessionLocal,
        execute_fn=_ExecuteSpy(),
        stale_doing_sec=30,
        startup_grace_sec=0,
        now_fn=lambda: now,
    )

    scheduler.tick()

    assert any(
        "stale recovery moved tasks from doing to blocked (count=1)" in msg
        for msg in log_messages
    )

    engine.dispose()


def test_cleanup_task_logs_enforces_retention_days_and_max_rows(tmp_path):
    engine, SessionLocal = _build_session_factory(tmp_path, "recovery_log_cleanup.db")
    now = datetime.now(timezone.utc)
    task_id = _insert_task(SessionLocal, title="log-owner", status="done", attempt=1)

    with SessionLocal() as session:
        logs = []
        logs.append(
            TaskLog(
                task_id=task_id,
                level="info",
                source="scheduler",
                message="old-log",
                ts=now - timedelta(days=20),
            )
        )
        for i in range(10010):
            logs.append(
                TaskLog(
                    task_id=task_id,
                    level="info",
                    source="scheduler",
                    message=f"new-log-{i}",
                    ts=now - timedelta(days=1),
                )
            )
        session.add_all(logs)
        session.commit()

    with SessionLocal() as session:
        deleted_rows = cleanup_task_logs(
            session,
            now=now,
            retention_days=14,
            max_rows_per_task=10000,
        )

    assert deleted_rows >= 11

    with SessionLocal() as session:
        remaining_logs = session.scalars(
            select(TaskLog).where(TaskLog.task_id == task_id).order_by(TaskLog.id.asc())
        ).all()
        assert len(remaining_logs) == 10000
        cutoff = (now - timedelta(days=14)).replace(tzinfo=None)
        assert all(log.ts >= cutoff for log in remaining_logs)

    engine.dispose()


def test_scheduler_runs_log_cleanup_hourly(tmp_path):
    engine, SessionLocal = _build_session_factory(tmp_path, "recovery_hourly_cleanup.db")
    now = datetime.now(timezone.utc)
    task_id = _insert_task(SessionLocal, title="cleanup-owner", status="done", attempt=1)

    with SessionLocal() as session:
        session.add(
            TaskLog(
                task_id=task_id,
                level="info",
                source="scheduler",
                message="old-log",
                ts=now - timedelta(days=30),
            )
        )
        session.commit()

    clock = _FakeClock(start=0.0)
    scheduler = Scheduler(
        session_factory=SessionLocal,
        execute_fn=_ExecuteSpy(),
        monotonic_fn=clock.monotonic,
        now_fn=lambda: now,
        startup_grace_sec=0,
        cleanup_interval_sec=3600,
    )

    scheduler.tick()

    with SessionLocal() as session:
        remaining = session.scalar(select(TaskLog).where(TaskLog.task_id == task_id))
        assert remaining is not None

    clock.advance(3601)
    scheduler.tick()

    with SessionLocal() as session:
        remaining = session.scalar(select(TaskLog).where(TaskLog.task_id == task_id))
        assert remaining is None

    engine.dispose()


def test_scheduler_run_forever_logs_and_continues_after_tick_exception(monkeypatch, tmp_path):
    engine, SessionLocal = _build_session_factory(tmp_path, "recovery_tick_exception.db")

    scheduler = Scheduler(session_factory=SessionLocal, execute_fn=_ExecuteSpy())

    calls = {"count": 0}

    def _raising_tick():
        calls["count"] += 1
        if calls["count"] == 1:
            raise RuntimeError("tick boom")
        return None

    sleep_calls: list[float] = []

    def _fake_sleep(sec: float) -> None:
        sleep_calls.append(sec)
        if len(sleep_calls) >= 2:
            raise StopIteration

    logged: list[str] = []

    class _LoggerSpy:
        def exception(self, msg, *args):
            logged.append(msg % args if args else msg)

    monkeypatch.setattr(scheduler, "tick", _raising_tick)
    monkeypatch.setattr(scheduler_module, "logger", _LoggerSpy())

    with pytest.raises(StopIteration):
        scheduler.run_forever(tick_interval_sec=0.25, sleep_fn=_fake_sleep)

    assert calls["count"] == 2
    assert sleep_calls == [0.25, 0.25]
    assert any("scheduler tick failed" in msg for msg in logged)

    engine.dispose()


def test_scheduler_uses_configured_heartbeat_interval_for_default_executor(monkeypatch, tmp_path):
    engine, SessionLocal = _build_session_factory(tmp_path, "recovery_heartbeat_interval.db")

    _insert_task(SessionLocal, title="todo", status="todo", attempt=0)

    observed: dict[str, float | int | None] = {"heartbeat_interval_sec": None}

    def _fake_execute_task(_session_factory, _spec, *, heartbeat_interval_sec, **_kwargs):
        observed["heartbeat_interval_sec"] = heartbeat_interval_sec
        return 0

    monkeypatch.setattr(scheduler_module, "execute_task", _fake_execute_task)

    scheduler = Scheduler(
        session_factory=SessionLocal,
        heartbeat_interval_sec=17,
    )

    claimed_task_id = scheduler.tick()

    assert claimed_task_id is not None
    assert observed["heartbeat_interval_sec"] == 17

    engine.dispose()


def test_scheduler_cleanup_failure_does_not_break_tick(monkeypatch, tmp_path):
    engine, SessionLocal = _build_session_factory(tmp_path, "recovery_cleanup_failure.db")
    now = datetime.now(timezone.utc)
    todo_id = _insert_task(SessionLocal, title="todo-after-cleanup-failure", status="todo", attempt=0)

    clock = _FakeClock(start=0.0)
    scheduler = Scheduler(
        session_factory=SessionLocal,
        execute_fn=_ExecuteSpy(),
        monotonic_fn=clock.monotonic,
        now_fn=lambda: now,
        startup_grace_sec=0,
        cleanup_interval_sec=0,
    )

    logger_messages = []

    def _raising_cleanup(*_args, **_kwargs):
        raise RuntimeError("cleanup boom")

    class _LoggerSpy:
        def exception(self, msg, *args):
            logger_messages.append(msg % args if args else msg)

    monkeypatch.setattr(scheduler_module, "cleanup_task_logs", _raising_cleanup)
    monkeypatch.setattr(scheduler_module, "logger", _LoggerSpy())

    claimed_task_id = scheduler.tick()

    assert claimed_task_id == todo_id
    assert any("cleanup_task_logs failed" in msg for msg in logger_messages)

    engine.dispose()


def test_settings_defaults_match_task5_spec():
    assert settings.scheduler_tick_sec == 3
    assert settings.heartbeat_interval_sec == 10
    assert settings.stale_doing_sec == 60
    assert settings.task_timeout_sec == 7200


def test_settings_reads_runtime_config_from_env(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "sqlite:///./runtime-test.db")
    monkeypatch.setenv("SCHEDULER_TICK_SEC", "9")
    monkeypatch.setenv("HEARTBEAT_INTERVAL_SEC", "11")
    monkeypatch.setenv("STALE_DOING_SEC", "77")
    monkeypatch.setenv("TASK_TIMEOUT_SEC", "99")

    import app.config as config_module

    config_module = importlib.reload(config_module)
    loaded = config_module.Settings()

    assert loaded.database_url == "sqlite:///./runtime-test.db"
    assert loaded.scheduler_tick_sec == 9
    assert loaded.heartbeat_interval_sec == 11
    assert loaded.stale_doing_sec == 77
    assert loaded.task_timeout_sec == 99
