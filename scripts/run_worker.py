from __future__ import annotations

from app.db import SessionLocal
from app.scheduler import Scheduler


def main() -> None:
    scheduler = Scheduler(session_factory=SessionLocal)
    scheduler.run_forever(tick_interval_sec=2.0)


if __name__ == "__main__":
    main()
