import enum
import uuid
from datetime import datetime, timezone

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, Index, Integer, String, Text, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class TaskRunner(str, enum.Enum):
    CLAUDE = "claude"
    CODEX = "codex"


class TaskStatus(str, enum.Enum):
    TODO = "todo"
    DOING = "doing"
    WAITING_INPUT = "waiting_input"
    BLOCKED = "blocked"
    DONE = "done"


class TaskLogLevel(str, enum.Enum):
    INFO = "info"
    ERROR = "error"


class TaskLogSource(str, enum.Enum):
    SCHEDULER = "scheduler"
    EXECUTOR = "executor"
    RUNNER = "runner"
    USER = "user"


class Task(Base):
    __tablename__ = "tasks"
    __table_args__ = (
        CheckConstraint("runner IN ('claude', 'codex')", name="ck_tasks_runner"),
        CheckConstraint("status IN ('todo', 'doing', 'waiting_input', 'blocked', 'done')", name="ck_tasks_status"),
        Index("idx_tasks_status_created_at", "status", "created_at"),
        Index("idx_tasks_created_at", "created_at"),
        Index(
            "uq_tasks_single_doing",
            "status",
            unique=True,
            sqlite_where=text("status = 'doing'"),
        ),
        Index(
            "uq_tasks_single_waiting_input",
            "status",
            unique=True,
            sqlite_where=text("status = 'waiting_input'"),
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    prompt: Mapped[str] = mapped_column(Text, nullable=False)
    runner: Mapped[str] = mapped_column(String(20), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default=TaskStatus.TODO.value)
    progress_text: Mapped[str] = mapped_column(Text, nullable=False, default="Queued")
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    error_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    input_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    input_answered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    pending_question: Mapped[str | None] = mapped_column(Text, nullable=True)
    pending_answer: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc)
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    logs: Mapped[list["TaskLog"]] = relationship("TaskLog", back_populates="task", cascade="all, delete-orphan")


class TaskLog(Base):
    __tablename__ = "task_logs"
    __table_args__ = (
        CheckConstraint("level IN ('info', 'error')", name="ck_task_logs_level"),
        CheckConstraint("source IN ('scheduler', 'executor', 'runner', 'user')", name="ck_task_logs_source"),
        Index("idx_task_logs_task_id_id", "task_id", "id"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(String(36), ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False)
    ts: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc)
    )
    level: Mapped[str] = mapped_column(String(20), nullable=False)
    source: Mapped[str] = mapped_column(String(20), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)

    task: Mapped[Task] = relationship("Task", back_populates="logs")
