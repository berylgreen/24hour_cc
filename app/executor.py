from __future__ import annotations

import os
import subprocess
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable

from sqlalchemy.orm import Session, sessionmaker

from app.config import settings
from app.models import Task, TaskLog

DEFAULT_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
DEFAULT_RUNNER_CWD = "/tmp"
ENV_ALLOWLIST = {
    "HOME",
    "LANG",
    "LC_ALL",
    "TERM",
    "HTTPS_PROXY",
    "HTTP_PROXY",
    "NO_PROXY",
}


@dataclass(frozen=True)
class RunnerTaskSpec:
    task_id: str
    title: str
    prompt: str
    runner: str
    timeout: int


def build_runner_command(runner: str) -> list[str]:
    if runner == "claude":
        return ["claude", "code", "--print", "--output-format", "text"]
    if runner == "codex":
        return ["codex", "exec"]
    raise ValueError(f"Unsupported runner: {runner}")


def _build_controlled_env(spec: RunnerTaskSpec) -> dict[str, str]:
    env: dict[str, str] = {
        "PATH": DEFAULT_PATH,
        "ORCH_TASK_ID": spec.task_id,
        "ORCH_TASK_TITLE": spec.title,
        "ORCH_RUNNER": spec.runner,
        "ORCH_TIMEOUT_SEC": str(spec.timeout),
    }
    for key in ENV_ALLOWLIST:
        value = os.environ.get(key)
        if value:
            env[key] = value
    return env


def _resolve_runner_cwd() -> str:
    configured_cwd = os.environ.get("ORCH_RUNNER_CWD")
    if configured_cwd:
        return configured_cwd
    return DEFAULT_RUNNER_CWD


def _append_log(session_factory: sessionmaker[Session], *, task_id: str, level: str, source: str, message: str) -> None:
    with session_factory() as session:
        session.add(TaskLog(task_id=task_id, level=level, source=source, message=message))
        session.commit()


def _update_heartbeat(session_factory: sessionmaker[Session], task_id: str) -> None:
    with session_factory() as session:
        task = session.get(Task, task_id)
        if task is None:
            return
        task.heartbeat_at = datetime.now(timezone.utc)
        session.commit()


def _update_progress_text(session_factory: sessionmaker[Session], task_id: str, progress_text: str) -> None:
    with session_factory() as session:
        task = session.get(Task, task_id)
        if task is None:
            return
        task.progress_text = progress_text
        session.commit()


def _finalize_status(
    session_factory: sessionmaker[Session],
    *,
    task_id: str,
    exit_code: int,
    error_reason: str | None,
) -> None:
    with session_factory() as session:
        task = session.get(Task, task_id)
        if task is None:
            return

        task.finished_at = datetime.now(timezone.utc)
        if exit_code == 0 and error_reason is None:
            task.status = "done"
            task.error_reason = None
        else:
            task.status = "blocked"
            task.error_reason = error_reason or f"Runner exited with code {exit_code}"
        session.commit()


def _drain_stream(
    session_factory: sessionmaker[Session],
    *,
    task_id: str,
    stream,
    level: str,
) -> None:
    if stream is None:
        return
    for raw_line in stream:
        message = raw_line.rstrip("\r\n")
        if message == "":
            continue
        _append_log(session_factory, task_id=task_id, level=level, source="runner", message=message)


def execute_task(
    session_factory: sessionmaker[Session],
    spec: RunnerTaskSpec,
    *,
    popen_factory: Callable[..., subprocess.Popen[str]] = subprocess.Popen,
    heartbeat_interval_sec: float = settings.heartbeat_interval_sec,
    terminate_grace_sec: float = 5.0,
    monotonic_fn: Callable[[], float] = time.monotonic,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> int:
    process: subprocess.Popen[str] | None = None
    timed_out = False

    try:
        _update_progress_text(session_factory, spec.task_id, "Preparing runner")
        cmd = build_runner_command(spec.runner)
        process = popen_factory(
            cmd,
            cwd=_resolve_runner_cwd(),
            env=_build_controlled_env(spec),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )

        if process.stdin is not None:
            process.stdin.write(spec.prompt)
            process.stdin.flush()
            process.stdin.close()

        stdout_thread = threading.Thread(
            target=_drain_stream,
            kwargs={
                "session_factory": session_factory,
                "task_id": spec.task_id,
                "stream": process.stdout,
                "level": "info",
            },
            daemon=True,
        )
        stderr_thread = threading.Thread(
            target=_drain_stream,
            kwargs={
                "session_factory": session_factory,
                "task_id": spec.task_id,
                "stream": process.stderr,
                "level": "error",
            },
            daemon=True,
        )
        stdout_thread.start()
        stderr_thread.start()

        _update_heartbeat(session_factory, spec.task_id)
        start = monotonic_fn()
        next_heartbeat_at = start + heartbeat_interval_sec

        while process.poll() is None:
            now = monotonic_fn()

            if now >= next_heartbeat_at:
                _update_heartbeat(session_factory, spec.task_id)
                next_heartbeat_at = now + heartbeat_interval_sec

            if now - start >= spec.timeout:
                timed_out = True
                process.terminate()
                grace_deadline = monotonic_fn() + terminate_grace_sec

                while process.poll() is None and monotonic_fn() < grace_deadline:
                    sleep_fn(0.05)

                if process.poll() is None:
                    process.kill()
                break

            sleep_fn(0.05)

        stdout_thread.join(timeout=1.0)
        stderr_thread.join(timeout=1.0)

        exit_code = process.poll()
        if exit_code is None:
            exit_code = -1

        error_reason: str | None = None
        if timed_out:
            error_reason = "timeout"
        elif exit_code != 0:
            error_reason = f"Runner exited with code {exit_code}"

        _finalize_status(
            session_factory,
            task_id=spec.task_id,
            exit_code=exit_code,
            error_reason=error_reason,
        )
        return exit_code

    except Exception as exc:
        if process is not None and process.poll() is None:
            process.kill()
        _finalize_status(
            session_factory,
            task_id=spec.task_id,
            exit_code=-1,
            error_reason=f"Executor exception: {exc}",
        )
        return -1
