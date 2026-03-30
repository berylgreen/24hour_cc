from __future__ import annotations

import time

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session


def _is_database_locked_error(exc: OperationalError) -> bool:
    message = str(exc).lower()
    return "database is locked" in message


def _is_single_doing_conflict(exc: IntegrityError) -> bool:
    message = str(exc).lower()
    return "uq_tasks_single_doing" in message or "unique constraint failed: tasks.status" in message


def claim_next_todo_task(
    session: Session,
    *,
    busy_timeout_ms: int = 5000,
    max_lock_retries: int = 3,
    lock_retry_backoff_seconds: float = 0.02,
) -> str | None:
    """Atomically claim the earliest todo task.

    Returns claimed task id, or None if no todo task is available.
    """
    attempts = max_lock_retries + 1

    for attempt_index in range(attempts):
        try:
            connection = session.connection()
            connection.exec_driver_sql(f"PRAGMA busy_timeout = {int(busy_timeout_ms)}")
            connection.exec_driver_sql("BEGIN IMMEDIATE")

            task_id = session.scalar(
                text(
                    """
                    SELECT id
                    FROM tasks
                    WHERE status = 'todo'
                    ORDER BY created_at ASC, id ASC
                    LIMIT 1
                    """
                )
            )

            if task_id is None:
                session.commit()
                return None

            update_result = session.execute(
                text(
                    """
                    UPDATE tasks
                    SET status = 'doing',
                        attempt = attempt + 1,
                        started_at = CURRENT_TIMESTAMP
                    WHERE id = :task_id
                      AND status = 'todo'
                    """
                ),
                {"task_id": task_id},
            )

            if update_result.rowcount == 1:
                session.commit()
                return str(task_id)

            session.rollback()
            continue

        except IntegrityError as exc:
            session.rollback()
            if _is_single_doing_conflict(exc):
                return None
            raise

        except OperationalError as exc:
            session.rollback()
            if _is_database_locked_error(exc) and attempt_index < max_lock_retries:
                time.sleep(lock_retry_backoff_seconds)
                continue
            raise
