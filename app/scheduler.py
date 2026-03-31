from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Callable

from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from app.config import settings
from app.executor import RunnerTaskSpec, execute_task
from app.models import Task
from app.repository import claim_next_todo_task


logger = logging.getLogger(__name__)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def mark_stale_doing_as_blocked(
    session: Session,
    *,
    stale_doing_sec: int = settings.stale_doing_sec,
    now: datetime | None = None,
) -> int:
    now = now or _utc_now()
    stale_before = now - timedelta(seconds=stale_doing_sec)
    result = session.execute(
        text(
            """
            UPDATE tasks
            SET status = 'blocked',
                error_reason = 'worker_interrupted',
                finished_at = :now
            WHERE status = 'doing'
              AND COALESCE(heartbeat_at, started_at) IS NOT NULL
              AND COALESCE(heartbeat_at, started_at) <= :stale_before
            """
        ),
        {"now": now, "stale_before": stale_before},
    )
    session.commit()
    return int(result.rowcount or 0)


def mark_expired_waiting_input_as_blocked(
    session: Session,
    *,
    input_wait_timeout_sec: int = settings.input_wait_timeout_sec,
    now: datetime | None = None,
) -> int:
    now = now or _utc_now()
    expired_before = now - timedelta(seconds=input_wait_timeout_sec)
    result = session.execute(
        text(
            """
            UPDATE tasks
            SET status = 'blocked',
                error_reason = 'input_timeout',
                finished_at = :now
            WHERE status = 'waiting_input'
              AND input_requested_at IS NOT NULL
              AND input_requested_at <= :expired_before
            """
        ),
        {"now": now, "expired_before": expired_before},
    )
    session.commit()
    return int(result.rowcount or 0)


def cleanup_task_logs(
    session: Session,
    *,
    now: datetime | None = None,
    retention_days: int = settings.log_retention_days,
    max_rows_per_task: int = settings.log_max_rows_per_task,
) -> int:
    now = now or _utc_now()
    cutoff = now - timedelta(days=retention_days)

    deleted_rows = 0

    delete_old = session.execute(
        text(
            """
            DELETE FROM task_logs
            WHERE ts < :cutoff
            """
        ),
        {"cutoff": cutoff},
    )
    deleted_rows += int(delete_old.rowcount or 0)

    delete_overflow = session.execute(
        text(
            """
            DELETE FROM task_logs
            WHERE id IN (
                SELECT id
                FROM (
                    SELECT id,
                           ROW_NUMBER() OVER (
                               PARTITION BY task_id
                               ORDER BY id DESC
                           ) AS rn
                    FROM task_logs
                ) ranked
                WHERE rn > :max_rows
            )
            """
        ),
        {"max_rows": max_rows_per_task},
    )
    deleted_rows += int(delete_overflow.rowcount or 0)

    session.commit()
    return deleted_rows


class Scheduler:
    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session],
        execute_fn: Callable[[sessionmaker[Session], RunnerTaskSpec], int] | None = None,
        stale_doing_sec: int = settings.stale_doing_sec,
        startup_grace_sec: int = settings.startup_grace_sec,
        cleanup_interval_sec: int = settings.cleanup_interval_sec,
        task_timeout_sec: int = settings.task_timeout_sec,
        heartbeat_interval_sec: int = settings.heartbeat_interval_sec,
        now_fn: Callable[[], datetime] = _utc_now,
        monotonic_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.session_factory = session_factory
        self.heartbeat_interval_sec = heartbeat_interval_sec
        if execute_fn is None:
            def _default_execute_fn(sf: sessionmaker[Session], spec: RunnerTaskSpec) -> int:
                return execute_task(
                    sf,
                    spec,
                    heartbeat_interval_sec=self.heartbeat_interval_sec,
                    input_wait_timeout_sec=settings.input_wait_timeout_sec,
                )

            self.execute_fn = _default_execute_fn
        else:
            self.execute_fn = execute_fn
        self.stale_doing_sec = stale_doing_sec
        self.startup_grace_sec = startup_grace_sec
        self.cleanup_interval_sec = cleanup_interval_sec
        self.task_timeout_sec = task_timeout_sec
        self.now_fn = now_fn
        self.monotonic_fn = monotonic_fn
        self.started_at_mono = self.monotonic_fn()
        self.next_cleanup_at_mono = self.started_at_mono + self.cleanup_interval_sec

    def _is_grace_elapsed(self) -> bool:
        elapsed = self.monotonic_fn() - self.started_at_mono
        return elapsed >= self.startup_grace_sec

    def tick(self) -> str | None:
        now = self.now_fn()
        now_mono = self.monotonic_fn()

        if self._is_grace_elapsed():
            with self.session_factory() as session:
                recovered_count = mark_stale_doing_as_blocked(
                    session,
                    stale_doing_sec=self.stale_doing_sec,
                    now=now,
                )
            if recovered_count > 0:
                logger.info(
                    "stale recovery moved tasks from doing to blocked (count=%s)",
                    recovered_count,
                )

            with self.session_factory() as session:
                expired_waiting_count = mark_expired_waiting_input_as_blocked(
                    session,
                    input_wait_timeout_sec=settings.input_wait_timeout_sec,
                    now=now,
                )
            if expired_waiting_count > 0:
                logger.info(
                    "input timeout moved tasks from waiting_input to blocked (count=%s)",
                    expired_waiting_count,
                )

        if now_mono >= self.next_cleanup_at_mono:
            try:
                with self.session_factory() as session:
                    cleanup_task_logs(session, now=now)
            except Exception:
                logger.exception("cleanup_task_logs failed")
            finally:
                self.next_cleanup_at_mono = now_mono + self.cleanup_interval_sec

        with self.session_factory() as session:
            doing_exists = (
                session.scalar(
                    text(
                        """
                        SELECT id
                        FROM tasks
                        WHERE status IN ('doing', 'waiting_input')
                        LIMIT 1
                        """
                    )
                )
                is not None
            )
        if doing_exists:
            return None

        with self.session_factory() as session:
            task_id = claim_next_todo_task(session)

        if task_id is None:
            return None

        with self.session_factory() as session:
            task = session.get(Task, task_id)
            if task is None:
                return None
            spec = RunnerTaskSpec(
                task_id=task.id,
                title=task.title,
                prompt=task.prompt,
                runner=task.runner,
                timeout=self.task_timeout_sec,
            )

        self.execute_fn(self.session_factory, spec)
        return task_id

    def run_forever(self, *, tick_interval_sec: float, sleep_fn: Callable[[float], None] = time.sleep) -> None:
        while True:
            try:
                self.tick()
            except Exception:
                logger.exception("scheduler tick failed")
            sleep_fn(tick_interval_sec)
