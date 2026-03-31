import uuid
from datetime import timezone

import app.db  # noqa: F401
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import Base, Task, TaskLog, TaskStatus


def test_status_enum_contains_required_states():
    assert {s.value for s in TaskStatus} == {"todo", "doing", "waiting_input", "blocked", "done"}


def test_tasks_table_has_required_indexes_and_partial_unique_constraint():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)

    inspector = inspect(engine)
    task_indexes = {idx["name"] for idx in inspector.get_indexes("tasks")}

    assert "idx_tasks_status_created_at" in task_indexes
    assert "idx_tasks_created_at" in task_indexes

    with engine.connect() as conn:
        index_rows = conn.execute(text("PRAGMA index_list('tasks')")).mappings().all()

    doing_unique_idx = next(
        row for row in index_rows if row["name"] == "uq_tasks_single_doing"
    )
    assert doing_unique_idx["unique"] == 1
    assert doing_unique_idx["partial"] == 1


def test_task_logs_table_has_required_index():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)

    inspector = inspect(engine)
    log_indexes = {idx["name"] for idx in inspector.get_indexes("task_logs")}

    assert "idx_task_logs_task_id_id" in log_indexes


def test_task_logs_insert_rejects_nonexistent_task_id():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)

    with Session(engine) as session:
        session.add(
            TaskLog(
                task_id=str(uuid.uuid4()),
                level="info",
                source="scheduler",
                message="orphan log",
            )
        )
        try:
            session.commit()
            assert False, "expected foreign key constraint to reject orphan task_log"
        except IntegrityError:
            session.rollback()


def test_deleting_task_row_cascades_to_task_logs():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)

    with Session(engine) as session:
        task = Task(title="t", prompt="p", runner="claude")
        session.add(task)
        session.flush()
        task_id = task.id

        session.add(TaskLog(task_id=task_id, level="info", source="scheduler", message="m"))
        session.commit()

        session.execute(text("DELETE FROM tasks WHERE id = :task_id"), {"task_id": task_id})
        session.commit()

        remaining_logs = session.scalar(
            text("SELECT COUNT(*) FROM task_logs WHERE task_id = :task_id"),
            {"task_id": task_id},
        )
        assert remaining_logs == 0


def test_tasks_table_enforces_single_doing_task():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)

    with Session(engine) as session:
        session.add(
            Task(
                title="first",
                prompt="p1",
                runner="claude",
                status="doing",
            )
        )
        session.commit()

        session.add(
            Task(
                title="second",
                prompt="p2",
                runner="codex",
                status="doing",
            )
        )
        try:
            session.commit()
            assert False, "expected unique partial index to reject second doing task"
        except IntegrityError:
            session.rollback()


def test_tasks_table_enforces_single_waiting_input_task():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)

    with Session(engine) as session:
        session.add(
            Task(
                title="first",
                prompt="p1",
                runner="claude",
                status="waiting_input",
            )
        )
        session.commit()

        session.add(
            Task(
                title="second",
                prompt="p2",
                runner="codex",
                status="waiting_input",
            )
        )
        try:
            session.commit()
            assert False, "expected unique partial index to reject second waiting_input task"
        except IntegrityError:
            session.rollback()


def test_tasklog_id_is_integer_primary_key_in_sqlite_for_autoincrement_semantics():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)

    with engine.connect() as conn:
        table_info = conn.execute(text("PRAGMA table_info('task_logs')")).mappings().all()

    id_col = next(col for col in table_info if col["name"] == "id")
    assert id_col["pk"] == 1
    assert id_col["type"].upper() == "INTEGER"


def test_datetime_defaults_are_timezone_aware_utc():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)

    with Session(engine) as session:
        task = Task(title="t", prompt="p", runner="claude")
        session.add(task)
        session.flush()

        log = TaskLog(task_id=task.id, level="info", source="scheduler", message="m")
        session.add(log)
        session.flush()

        assert task.created_at.tzinfo is not None
        assert task.created_at.utcoffset() == timezone.utc.utcoffset(task.created_at)
        assert log.ts.tzinfo is not None
        assert log.ts.utcoffset() == timezone.utc.utcoffset(log.ts)
