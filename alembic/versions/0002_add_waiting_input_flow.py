"""add waiting_input task flow

Revision ID: 0002_add_waiting_input_flow
Revises: 0001_init_tasks_and_logs
Create Date: 2026-03-30 00:30:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "0002_add_waiting_input_flow"
down_revision: str | None = "0001_init_tasks_and_logs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "tasks_new",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("prompt", sa.Text(), nullable=False),
        sa.Column("runner", sa.String(length=20), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="todo"),
        sa.Column("progress_text", sa.Text(), nullable=False, server_default="Queued"),
        sa.Column("attempt", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="3"),
        sa.Column("error_reason", sa.Text(), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("input_requested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("input_answered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("pending_question", sa.Text(), nullable=True),
        sa.Column("pending_answer", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("runner IN ('claude', 'codex')", name="ck_tasks_runner"),
        sa.CheckConstraint("status IN ('todo', 'doing', 'waiting_input', 'blocked', 'done')", name="ck_tasks_status"),
        sa.PrimaryKeyConstraint("id"),
    )

    op.execute(
        """
        INSERT INTO tasks_new (
            id, title, prompt, runner, status, progress_text, attempt, max_attempts,
            error_reason, heartbeat_at, input_requested_at, input_answered_at,
            pending_question, pending_answer, created_at, started_at, finished_at
        )
        SELECT
            id, title, prompt, runner, status, progress_text, attempt, max_attempts,
            error_reason, heartbeat_at, NULL, NULL,
            NULL, NULL, created_at, started_at, finished_at
        FROM tasks
        """
    )

    op.create_table(
        "task_logs_new",
        sa.Column("id", sa.BigInteger().with_variant(sa.Integer, "sqlite"), autoincrement=True, nullable=False),
        sa.Column("task_id", sa.String(length=36), nullable=False),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("level", sa.String(length=20), nullable=False),
        sa.Column("source", sa.String(length=20), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.CheckConstraint("level IN ('info', 'error')", name="ck_task_logs_level"),
        sa.CheckConstraint("source IN ('scheduler', 'executor', 'runner', 'user')", name="ck_task_logs_source"),
        sa.ForeignKeyConstraint(["task_id"], ["tasks_new.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sqlite_autoincrement=True,
    )

    op.execute(
        """
        INSERT INTO task_logs_new (id, task_id, ts, level, source, message)
        SELECT id, task_id, ts, level, source, message
        FROM task_logs
        """
    )

    op.drop_table("task_logs")
    op.drop_table("tasks")

    op.rename_table("tasks_new", "tasks")
    op.rename_table("task_logs_new", "task_logs")

    op.create_index("idx_tasks_created_at", "tasks", ["created_at"], unique=False)
    op.create_index("idx_tasks_status_created_at", "tasks", ["status", "created_at"], unique=False)
    op.create_index(
        "uq_tasks_single_doing",
        "tasks",
        ["status"],
        unique=True,
        sqlite_where=sa.text("status = 'doing'"),
    )
    op.create_index(
        "uq_tasks_single_waiting_input",
        "tasks",
        ["status"],
        unique=True,
        sqlite_where=sa.text("status = 'waiting_input'"),
    )
    op.create_index("idx_task_logs_task_id_id", "task_logs", ["task_id", "id"], unique=False)


def downgrade() -> None:
    op.create_table(
        "tasks_old",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("prompt", sa.Text(), nullable=False),
        sa.Column("runner", sa.String(length=20), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="todo"),
        sa.Column("progress_text", sa.Text(), nullable=False, server_default="Queued"),
        sa.Column("attempt", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="3"),
        sa.Column("error_reason", sa.Text(), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("runner IN ('claude', 'codex')", name="ck_tasks_runner"),
        sa.CheckConstraint("status IN ('todo', 'doing', 'blocked', 'done')", name="ck_tasks_status"),
        sa.PrimaryKeyConstraint("id"),
    )

    op.execute(
        """
        INSERT INTO tasks_old (
            id, title, prompt, runner, status, progress_text, attempt, max_attempts,
            error_reason, heartbeat_at, created_at, started_at, finished_at
        )
        SELECT
            id, title, prompt, runner,
            CASE WHEN status = 'waiting_input' THEN 'blocked' ELSE status END,
            progress_text, attempt, max_attempts,
            error_reason, heartbeat_at, created_at, started_at, finished_at
        FROM tasks
        """
    )

    op.create_table(
        "task_logs_old",
        sa.Column("id", sa.BigInteger().with_variant(sa.Integer, "sqlite"), autoincrement=True, nullable=False),
        sa.Column("task_id", sa.String(length=36), nullable=False),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("level", sa.String(length=20), nullable=False),
        sa.Column("source", sa.String(length=20), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.CheckConstraint("level IN ('info', 'error')", name="ck_task_logs_level"),
        sa.CheckConstraint("source IN ('scheduler', 'executor', 'runner')", name="ck_task_logs_source"),
        sa.ForeignKeyConstraint(["task_id"], ["tasks_old.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sqlite_autoincrement=True,
    )

    op.execute(
        """
        INSERT INTO task_logs_old (id, task_id, ts, level, source, message)
        SELECT id, task_id, ts, level,
               CASE WHEN source = 'user' THEN 'scheduler' ELSE source END,
               message
        FROM task_logs
        """
    )

    op.drop_table("task_logs")
    op.drop_table("tasks")

    op.rename_table("tasks_old", "tasks")
    op.rename_table("task_logs_old", "task_logs")

    op.create_index("idx_tasks_created_at", "tasks", ["created_at"], unique=False)
    op.create_index("idx_tasks_status_created_at", "tasks", ["status", "created_at"], unique=False)
    op.create_index(
        "uq_tasks_single_doing",
        "tasks",
        ["status"],
        unique=True,
        sqlite_where=sa.text("status = 'doing'"),
    )
    op.create_index("idx_task_logs_task_id_id", "task_logs", ["task_id", "id"], unique=False)
