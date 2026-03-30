from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    app_name: str = "ai-24x7-orchestrator"
    task_timeout_sec: int = 1800
    stale_doing_sec: int = 120
    startup_grace_sec: int = 15
    cleanup_interval_sec: int = 3600
    log_retention_days: int = 14
    log_max_rows_per_task: int = 10000


settings = Settings()
