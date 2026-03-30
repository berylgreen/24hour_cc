from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    app_name: str = "ai-24x7-orchestrator"


settings = Settings()
