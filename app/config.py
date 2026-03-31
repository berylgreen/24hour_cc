import os
from dataclasses import dataclass


def _get_env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    app_name: str = "ai-24x7-orchestrator"
    database_url: str = os.getenv("DATABASE_URL", "sqlite:///./orchestrator.db")
    scheduler_tick_sec: int = _get_env_int("SCHEDULER_TICK_SEC", 3)
    heartbeat_interval_sec: int = _get_env_int("HEARTBEAT_INTERVAL_SEC", 10)
    task_timeout_sec: int = _get_env_int("TASK_TIMEOUT_SEC", 7200)
    stale_doing_sec: int = _get_env_int("STALE_DOING_SEC", 60)
    input_wait_timeout_sec: int = _get_env_int("INPUT_WAIT_TIMEOUT_SEC", 600)
    startup_grace_sec: int = 15
    cleanup_interval_sec: int = 3600
    log_retention_days: int = 14
    log_max_rows_per_task: int = 10000


settings = Settings()
