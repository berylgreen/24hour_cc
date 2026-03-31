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

USER_LOCAL_BIN = os.path.join(os.path.expanduser("~"), ".local/bin")
DEFAULT_PATH = f"{USER_LOCAL_BIN}:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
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
INPUT_REQUEST_PREFIX = "ORCH_INPUT_REQUEST:"
RUNNER_INPUT_PROTOCOL_INSTRUCTION = (
    "If you need user input to continue, output one single line in this exact format: "
    "ORCH_INPUT_REQUEST:<your question>. Then wait for stdin input, continue execution after input, "
    "and do not treat that question as final output."
)


@dataclass(frozen=True)
class RunnerTaskSpec:
    task_id: str
    title: str
    prompt: str
    runner: str
    timeout: int


def build_runner_command(runner: str, *, prompt: str | None = None) -> list[str]:
    if runner == "claude":
        base = ["claude", "--print", "--output-format", "text"]
        if prompt is not None:
            return [*base, prompt]
        return base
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


def _mark_waiting_input(session_factory: sessionmaker[Session], task_id: str, question: str) -> None:
    with session_factory() as session:
        task = session.get(Task, task_id)
        if task is None:
            return
        if task.status not in {"doing", "waiting_input"}:
            return
        task.status = "waiting_input"
        task.progress_text = "Waiting for user input"
        task.pending_question = question
        if task.pending_answer is None:
            task.input_answered_at = None
        task.input_requested_at = datetime.now(timezone.utc)
        session.commit()


def _consume_pending_answer(session_factory: sessionmaker[Session], task_id: str) -> str | None:
    with session_factory() as session:
        task = session.get(Task, task_id)
        if task is None or task.pending_answer is None:
            return None
        answer = task.pending_answer
        task.pending_answer = None
        task.pending_question = None
        task.status = "doing"
        task.progress_text = "Runner resumed"
        session.commit()
        return answer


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

        waiting_for_answer = (
            task.status == "waiting_input"
            and task.pending_question is not None
            and task.pending_answer is None
            and error_reason is None
            and exit_code == 0
        )
        if waiting_for_answer:
            task.finished_at = None
            task.error_reason = None
            session.commit()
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
    on_message: Callable[[str, str], None] | None = None,
) -> None:
    if stream is None:
        return
    for raw_line in stream:
        message = raw_line.rstrip("\r\n")
        if message == "":
            continue
        _append_log(session_factory, task_id=task_id, level=level, source="runner", message=message)
        if on_message is not None:
            on_message(level, message)
        if level == "info" and message.startswith(INPUT_REQUEST_PREFIX):
            question = message[len(INPUT_REQUEST_PREFIX):].strip()
            if question == "":
                question = "Please provide input"
            _mark_waiting_input(session_factory, task_id, question)


def execute_task(
    session_factory: sessionmaker[Session],
    spec: RunnerTaskSpec,
    *,
    popen_factory: Callable[..., subprocess.Popen[str]] = subprocess.Popen,
    heartbeat_interval_sec: float = settings.heartbeat_interval_sec,
    input_wait_timeout_sec: float = settings.input_wait_timeout_sec,
    terminate_grace_sec: float = 5.0,
    monotonic_fn: Callable[[], float] = time.monotonic,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> int:
    process: subprocess.Popen[str] | None = None
    timed_out = False
    input_timed_out = False

    try:
        _update_progress_text(session_factory, spec.task_id, "Preparing runner")
        initial_prompt = f"{spec.prompt}\n\n{RUNNER_INPUT_PROTOCOL_INSTRUCTION}"
        cmd = build_runner_command(
            spec.runner,
            prompt=initial_prompt if spec.runner == "claude" else None,
        )
        stdin_target = subprocess.DEVNULL if spec.runner == "claude" else subprocess.PIPE
        process = popen_factory(
            cmd,
            cwd=_resolve_runner_cwd(),
            env=_build_controlled_env(spec),
            stdin=stdin_target,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )

        if process.stdin is not None and spec.runner != "claude":
            process.stdin.write(initial_prompt)
            process.stdin.flush()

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
        waiting_started_at: float | None = None

        while process.poll() is None:
            now = monotonic_fn()

            if now >= next_heartbeat_at:
                _update_heartbeat(session_factory, spec.task_id)
                next_heartbeat_at = now + heartbeat_interval_sec

            with session_factory() as session:
                current_task = session.get(Task, spec.task_id)
                current_status = current_task.status if current_task is not None else None

            if current_status == "waiting_input":
                if waiting_started_at is None:
                    waiting_started_at = now
                answer = _consume_pending_answer(session_factory, spec.task_id)
                if answer is not None and process.stdin is not None:
                    process.stdin.write(f"{answer}\n")
                    process.stdin.flush()
                    waiting_started_at = None
                elif waiting_started_at is not None and now - waiting_started_at >= input_wait_timeout_sec:
                    input_timed_out = True
                    process.terminate()
                    grace_deadline = monotonic_fn() + terminate_grace_sec
                    while process.poll() is None and monotonic_fn() < grace_deadline:
                        sleep_fn(0.05)
                    if process.poll() is None:
                        process.kill()
                    break
            else:
                waiting_started_at = None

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

        if process.stdin is not None and not process.stdin.closed:
            process.stdin.close()

        stdout_thread.join(timeout=1.0)
        stderr_thread.join(timeout=1.0)

        exit_code = process.poll()
        if exit_code is None:
            exit_code = -1

        error_reason: str | None = None
        if input_timed_out:
            error_reason = "input_timeout"
        elif timed_out:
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
