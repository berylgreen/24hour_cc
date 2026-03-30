from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import Base, Task, TaskStatus


def test_status_enum_contains_required_states():
    assert {s.value for s in TaskStatus} == {"todo", "doing", "blocked", "done"}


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
