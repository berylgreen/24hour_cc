from __future__ import annotations

import subprocess
import threading
import time
from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.executor import (
    DEFAULT_PATH,
    DEFAULT_RUNNER_CWD,
    RUNNER_INPUT_PROTOCOL_INSTRUCTION,
    RunnerTaskSpec,
    build_runner_command,
    execute_task,
)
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


class _BlockingLineStream:
    def __init__(self) -> None:
        self._lines: list[str] = []
        self._closed = False
        self._cv = threading.Condition()

    def push(self, line: str) -> None:
        with self._cv:
            self._lines.append(line)
            self._cv.notify_all()

    def close(self) -> None:
        with self._cv:
            self._closed = True
            self._cv.notify_all()

    def __iter__(self):
        return self

    def __next__(self) -> str:
        with self._cv:
            while not self._lines and not self._closed:
                self._cv.wait(timeout=0.05)
            if self._lines:
                return self._lines.pop(0)
            raise StopIteration


class _StreamingFakeProcess:
    def __init__(self) -> None:
        self.stdout = _BlockingLineStream()
        self.stderr = _BlockingLineStream()
        self.stdin = _DummyStdin()
        self._returncode: int | None = None
        self.terminated = False
        self.killed = False

    def poll(self) -> int | None:
        return self._returncode

    def finish(self, returncode: int) -> None:
        self._returncode = returncode
        self.stdout.close()
        self.stderr.close()

    def terminate(self) -> None:
        self.terminated = True
        self.finish(143)

    def kill(self) -> None:
        self.killed = True
        self.finish(-9)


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


class _ProgressCapturingProcessFactory(_ProcessFactory):
    def __init__(self, process: _FakeProcess, *, session_factory, task_id: str) -> None:
        super().__init__(process)
        self.session_factory = session_factory
        self.task_id = task_id
        self.progress_text_at_launch: str | None = None

    def __call__(self, cmd, **kwargs):
        with self.session_factory() as session:
            task = session.get(Task, self.task_id)
            self.progress_text_at_launch = task.progress_text if task is not None else None
        return super().__call__(cmd, **kwargs)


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


def _build_spec(task_id: str, *, title: str = "demo", prompt: str = "x", runner: str = "claude", timeout: int = 30) -> RunnerTaskSpec:
    return RunnerTaskSpec(task_id=task_id, title=title, prompt=prompt, runner=runner, timeout=timeout)


def test_runner_task_spec_contract_is_complete():
    spec = _build_spec("task-1", title="Title", prompt="Prompt", runner="claude", timeout=42)

    assert spec.task_id == "task-1"
    assert spec.title == "Title"
    assert spec.prompt == "Prompt"
    assert spec.runner == "claude"
    assert spec.timeout == 42


def test_build_runner_command_maps_runner_contract():
    assert build_runner_command("claude") == ["claude", "--print", "--output-format", "text"]
    assert build_runner_command("claude", prompt="hello") == ["claude", "--print", "--output-format", "text", "hello"]
    assert build_runner_command("codex") == ["codex", "exec"]
    with pytest.raises(ValueError, match="Unsupported runner"):
        build_runner_command("unknown")


def test_execute_task_streams_logs_and_marks_done(tmp_path):
    engine, SessionLocal = _build_session_factory(tmp_path, "executor_done.db")
    task_id = _insert_doing_task(SessionLocal, runner="claude")
    proc = _FakeProcess(stdout_lines=["line-1\n", "line-2\n"], stderr_lines=["err-1\n"], returncode=0)
    popen_factory = _ProcessFactory(proc)

    spec = _build_spec(task_id, title="T", prompt="hello from prompt", runner="claude", timeout=30)

    exit_code = execute_task(
        SessionLocal,
        spec,
        popen_factory=popen_factory,
        heartbeat_interval_sec=1,
        monotonic_fn=_AdvancingClock(step=1.1).monotonic,
        sleep_fn=lambda _s: None,
    )

    assert exit_code == 0
    assert popen_factory.calls[0]["stdin"] == subprocess.DEVNULL
    assert proc.stdin.closed is True
    assert "hello from prompt" in popen_factory.calls[0]["cmd"][-1]
    assert RUNNER_INPUT_PROTOCOL_INSTRUCTION in popen_factory.calls[0]["cmd"][-1]
    assert popen_factory.calls[0]["cmd"][0:4] == ["claude", "--print", "--output-format", "text"]
    assert popen_factory.calls[0]["cwd"] == DEFAULT_RUNNER_CWD
    assert popen_factory.calls[0]["env"]["PATH"] == DEFAULT_PATH
    assert popen_factory.calls[0]["env"]["ORCH_TASK_ID"] == task_id
    assert popen_factory.calls[0]["env"]["ORCH_TASK_TITLE"] == "T"
    assert popen_factory.calls[0]["env"]["ORCH_RUNNER"] == "claude"
    assert popen_factory.calls[0]["env"]["ORCH_TIMEOUT_SEC"] == "30"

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


def test_execute_task_streams_logs_continuously_before_exit(tmp_path):
    engine, SessionLocal = _build_session_factory(tmp_path, "executor_continuous_stream.db")
    task_id = _insert_doing_task(SessionLocal, runner="claude")
    proc = _StreamingFakeProcess()
    popen_factory = _ProcessFactory(proc)

    spec = _build_spec(task_id, title="Live", prompt="p", runner="claude", timeout=30)

    run_thread = threading.Thread(
        target=execute_task,
        args=(SessionLocal, spec),
        kwargs={"popen_factory": popen_factory},
    )
    run_thread.start()

    proc.stdout.push("live-line\n")

    deadline = time.time() + 1.0
    seen = False
    while time.time() < deadline:
        with SessionLocal() as session:
            logs = session.scalars(select(TaskLog).where(TaskLog.task_id == task_id).order_by(TaskLog.id.asc())).all()
            messages = [log.message for log in logs]
            if "live-line" in messages:
                seen = True
                break
        time.sleep(0.02)

    assert seen is True

    proc.finish(0)
    run_thread.join(timeout=2.0)
    assert run_thread.is_alive() is False

    with SessionLocal() as session:
        task = session.get(Task, task_id)
        assert task is not None
        assert task.status == "done"

    engine.dispose()


def test_execute_task_sets_progress_text_before_launch(tmp_path):
    engine, SessionLocal = _build_session_factory(tmp_path, "executor_progress_before_launch.db")
    task_id = _insert_doing_task(SessionLocal, runner="claude")
    proc = _FakeProcess(stdout_lines=[], stderr_lines=[], returncode=0)
    popen_factory = _ProgressCapturingProcessFactory(proc, session_factory=SessionLocal, task_id=task_id)

    exit_code = execute_task(
        SessionLocal,
        _build_spec(task_id, runner="claude", timeout=30),
        popen_factory=popen_factory,
        monotonic_fn=_AdvancingClock(step=1.0).monotonic,
        sleep_fn=lambda _s: None,
    )

    assert exit_code == 0
    assert popen_factory.progress_text_at_launch == "Preparing runner"

    with SessionLocal() as session:
        task = session.get(Task, task_id)
        assert task is not None
        assert task.progress_text == "Preparing runner"

    engine.dispose()


def test_execute_task_non_zero_exit_marks_blocked(tmp_path):
    engine, SessionLocal = _build_session_factory(tmp_path, "executor_non_zero.db")
    task_id = _insert_doing_task(SessionLocal, runner="codex")
    proc = _FakeProcess(stdout_lines=[], stderr_lines=["boom\n"], returncode=7)

    spec = _build_spec(task_id, runner="codex", timeout=30)

    exit_code = execute_task(
        SessionLocal,
        spec,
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

    spec = _build_spec(task_id, runner="claude", timeout=2)

    exit_code = execute_task(
        SessionLocal,
        spec,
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
        assert task.error_reason == "timeout"

    engine.dispose()


def test_execute_task_enters_waiting_input_when_marker_is_emitted(tmp_path):
    engine, SessionLocal = _build_session_factory(tmp_path, "executor_waiting_input.db")
    task_id = _insert_doing_task(SessionLocal, runner="claude")
    proc = _StreamingFakeProcess()
    popen_factory = _ProcessFactory(proc)

    spec = _build_spec(task_id, title="ask", prompt="p", runner="claude", timeout=60)

    run_thread = threading.Thread(
        target=execute_task,
        args=(SessionLocal, spec),
        kwargs={"popen_factory": popen_factory},
        daemon=True,
    )
    run_thread.start()

    proc.stdout.push("ORCH_INPUT_REQUEST:Please confirm\n")

    deadline = time.time() + 1.5
    observed_waiting = False
    while time.time() < deadline:
        with SessionLocal() as session:
            task = session.get(Task, task_id)
            if task is not None and task.status == "waiting_input":
                observed_waiting = True
                break
        time.sleep(0.02)

    with SessionLocal() as session:
        task = session.get(Task, task_id)
        assert task is not None
        task.pending_answer = "confirmed"
        session.commit()

    proc.finish(0)
    run_thread.join(timeout=2.0)

    assert observed_waiting is True
    assert run_thread.is_alive() is False

    with SessionLocal() as session:
        task = session.get(Task, task_id)
        assert task is not None
        assert task.status == "done"

    engine.dispose()


def test_execute_task_keeps_waiting_input_if_runner_exits_after_marker(tmp_path):
    engine, SessionLocal = _build_session_factory(tmp_path, "executor_waiting_input_exit.db")
    task_id = _insert_doing_task(SessionLocal, runner="claude")
    proc = _FakeProcess(
        stdout_lines=["ORCH_INPUT_REQUEST:Need your choice\n"],
        stderr_lines=[],
        returncode=0,
    )

    exit_code = execute_task(
        SessionLocal,
        _build_spec(task_id, title="ask", prompt="p", runner="claude", timeout=60),
        popen_factory=_ProcessFactory(proc),
        monotonic_fn=_AdvancingClock(step=1.0).monotonic,
        sleep_fn=lambda _s: None,
    )

    assert exit_code == 0

    with SessionLocal() as session:
        task = session.get(Task, task_id)
        assert task is not None
        assert task.status == "waiting_input"
        assert task.pending_question == "Need your choice"
        assert task.finished_at is None

    engine.dispose()
