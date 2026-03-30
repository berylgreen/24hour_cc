"""init tasks and task_logs schema

Revision ID: 0001_init_tasks_and_logs
Revises:
Create Date: 2026-03-30 00:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "0001_init_tasks_and_logs"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "tasks",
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
    op.create_index("idx_tasks_created_at", "tasks", ["created_at"], unique=False)
    op.create_index("idx_tasks_status_created_at", "tasks", ["status", "created_at"], unique=False)
    op.create_index(
        "uq_tasks_single_doing",
        "tasks",
        ["status"],
        unique=True,
        sqlite_where=sa.text("status = 'doing'"),
    )

    op.create_table(
        "task_logs",
        sa.Column("id", sa.BigInteger().with_variant(sa.Integer, "sqlite"), autoincrement=True, nullable=False),
        sa.Column("task_id", sa.String(length=36), nullable=False),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("level", sa.String(length=20), nullable=False),
        sa.Column("source", sa.String(length=20), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.CheckConstraint("level IN ('info', 'error')", name="ck_task_logs_level"),
        sa.CheckConstraint("source IN ('scheduler', 'executor', 'runner')", name="ck_task_logs_source"),
        sa.ForeignKeyConstraint(["task_id"], ["tasks.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sqlite_autoincrement=True,
    )
    op.create_index("idx_task_logs_task_id_id", "task_logs", ["task_id", "id"], unique=False)


def downgrade() -> None:
    op.drop_index("idx_task_logs_task_id_id", table_name="task_logs")
    op.drop_table("task_logs")

    op.drop_index("uq_tasks_single_doing", table_name="tasks")
    op.drop_index("idx_tasks_status_created_at", table_name="tasks")
    op.drop_index("idx_tasks_created_at", table_name="tasks")
    op.drop_table("tasks")
