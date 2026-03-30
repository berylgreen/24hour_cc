from __future__ import annotations

from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.executor import RunnerTaskSpec, build_runner_command, execute_task
from app.models import Base, Task, TaskLog


class _DummyStdin:
    def __init__(self) -> None:
        self.buffer: list[str] = []
        self.closed = False

    def write(self, data: str) -> None:
        self.buffer.append(data)

    def flush(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True


class _FakeProcess:
    def __init__(
        self,
        *,
        stdout_lines: list[str],
        stderr_lines: list[str],
        returncode: int | None,
        ignore_terminate: bool = False,
    ) -> None:
        self.stdout = iter(stdout_lines)
        self.stderr = iter(stderr_lines)
        self.stdin = _DummyStdin()
        self._returncode = returncode
        self._ignore_terminate = ignore_terminate
        self.terminated = False
        self.killed = False

    @property
    def returncode(self) -> int | None:
        return self._returncode

    def poll(self) -> int | None:
        return self._returncode

    def terminate(self) -> None:
        self.terminated = True
        if not self._ignore_terminate:
            self._returncode = 143

    def kill(self) -> None:
        self.killed = True
        self._returncode = -9

    def wait(self, timeout: float | None = None) -> int:  # pragma: no cover
        return int(self._returncode or 0)


class _AdvancingClock:
    def __init__(self, step: float = 1.0) -> None:
        self.value = 0.0
        self.step = step

    def monotonic(self) -> float:
        self.value += self.step
        return self.value


class _ProcessFactory:
    def __init__(self, process: _FakeProcess) -> None:
        self.process = process
        self.calls: list[dict] = []

    def __call__(self, cmd, **kwargs):
        self.calls.append({"cmd": cmd, **kwargs})
        return self.process


def _build_session_factory(tmp_path, name: str = "executor.db"):
    db_path = tmp_path / name
    engine = create_engine(
        f"sqlite+pysqlite:///{db_path}",
        future=True,
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    return engine, sessionmaker(bind=engine, autocommit=False, autoflush=False, future=True)


def _insert_doing_task(session_factory, *, runner: str = "claude") -> str:
    with session_factory() as session:
        task = Task(
            title="t",
            prompt="p",
            runner=runner,
            status="doing",
            attempt=1,
            started_at=datetime.now(timezone.utc),
        )
        session.add(task)
        session.commit()
        return task.id


def test_build_runner_command_maps_runner_contract():
    assert build_runner_command("claude") == ["claude", "code", "--print", "--output-format", "text"]
    assert build_runner_command("codex") == ["codex", "exec"]
    with pytest.raises(ValueError, match="Unsupported runner"):
        build_runner_command("unknown")


def test_execute_task_streams_logs_and_marks_done(tmp_path):
    engine, SessionLocal = _build_session_factory(tmp_path, "executor_done.db")
    task_id = _insert_doing_task(SessionLocal, runner="claude")
    proc = _FakeProcess(stdout_lines=["line-1\n", "line-2\n"], stderr_lines=["err-1\n"], returncode=0)
    popen_factory = _ProcessFactory(proc)

    spec = RunnerTaskSpec(task_id=task_id, title="demo", prompt="hello from prompt", runner="claude", timeout=30)

    exit_code = execute_task(
        SessionLocal,
        spec,
        runner_cwd="/tmp",
        popen_factory=popen_factory,
        heartbeat_interval_sec=1,
        monotonic_fn=_AdvancingClock(step=1.1).monotonic,
        sleep_fn=lambda _s: None,
    )

    assert exit_code == 0
    assert proc.stdin.buffer == ["hello from prompt"]
    assert proc.stdin.closed is True
    assert popen_factory.calls[0]["cmd"] == ["claude", "code", "--print", "--output-format", "text"]
    assert popen_factory.calls[0]["cwd"] == "/tmp"
    assert isinstance(popen_factory.calls[0]["env"]["PATH"], str)

    with SessionLocal() as session:
        task = session.get(Task, task_id)
        assert task is not None
        assert task.status == "done"
        assert task.error_reason is None
        assert task.finished_at is not None
        assert task.heartbeat_at is not None

        logs = session.scalars(select(TaskLog).where(TaskLog.task_id == task_id).order_by(TaskLog.id.asc())).all()
        assert [log.message for log in logs] == ["line-1", "line-2", "err-1"]
        assert [log.level for log in logs] == ["info", "info", "error"]

    engine.dispose()


def test_execute_task_non_zero_exit_marks_blocked(tmp_path):
    engine, SessionLocal = _build_session_factory(tmp_path, "executor_non_zero.db")
    task_id = _insert_doing_task(SessionLocal, runner="codex")
    proc = _FakeProcess(stdout_lines=[], stderr_lines=["boom\n"], returncode=7)

    spec = RunnerTaskSpec(task_id=task_id, title="demo", prompt="x", runner="codex", timeout=30)

    exit_code = execute_task(
        SessionLocal,
        spec,
        runner_cwd="/tmp",
        popen_factory=_ProcessFactory(proc),
        monotonic_fn=_AdvancingClock(step=1.0).monotonic,
        sleep_fn=lambda _s: None,
    )

    assert exit_code == 7

    with SessionLocal() as session:
        task = session.get(Task, task_id)
        assert task is not None
        assert task.status == "blocked"
        assert "code 7" in (task.error_reason or "")

    engine.dispose()


def test_execute_task_timeout_uses_sigterm_then_sigkill(tmp_path):
    engine, SessionLocal = _build_session_factory(tmp_path, "executor_timeout.db")
    task_id = _insert_doing_task(SessionLocal, runner="claude")
    proc = _FakeProcess(stdout_lines=[], stderr_lines=[], returncode=None, ignore_terminate=True)

    spec = RunnerTaskSpec(task_id=task_id, title="demo", prompt="x", runner="claude", timeout=2)

    exit_code = execute_task(
        SessionLocal,
        spec,
        runner_cwd="/tmp",
        popen_factory=_ProcessFactory(proc),
        monotonic_fn=_AdvancingClock(step=1.0).monotonic,
        sleep_fn=lambda _s: None,
        terminate_grace_sec=1,
    )

    assert exit_code == -9
    assert proc.terminated is True
    assert proc.killed is True

    with SessionLocal() as session:
        task = session.get(Task, task_id)
        assert task is not None
        assert task.status == "blocked"
        assert "timed out" in (task.error_reason or "")

    engine.dispose()
