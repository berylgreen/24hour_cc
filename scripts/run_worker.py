from __future__ import annotations

from app.config import settings
from app.db import SessionLocal
from app.scheduler import Scheduler


def main() -> None:
    scheduler = Scheduler(session_factory=SessionLocal)
    scheduler.run_forever(tick_interval_sec=settings.scheduler_tick_sec)


if __name__ == "__main__":
    main()
