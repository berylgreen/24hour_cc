from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import Depends, FastAPI
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import settings
from app.db import get_db_session
from app.routers.api import router as api_router
from app.routers.ui import router as ui_router

BASE_DIR = Path(__file__).resolve().parent

app = FastAPI(title=settings.app_name)
app.include_router(api_router)
app.include_router(ui_router)
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")


@app.get("/healthz")
def healthz(db: Session = Depends(get_db_session)) -> dict[str, object]:
    now = datetime.now(timezone.utc)
    stale_before = now - timedelta(seconds=settings.stale_doing_sec)

    db_ok = True
    doing_count = 0
    stale_doing_count = 0

    try:
        db.execute(text("SELECT 1"))
        doing_count = int(
            db.scalar(
                text(
                    """
                    SELECT COUNT(1)
                    FROM tasks
                    WHERE status = 'doing'
                    """
                )
            )
            or 0
        )
        stale_doing_count = int(
            db.scalar(
                text(
                    """
                    SELECT COUNT(1)
                    FROM tasks
                    WHERE status = 'doing'
                      AND COALESCE(heartbeat_at, started_at) IS NOT NULL
                      AND COALESCE(heartbeat_at, started_at) <= :stale_before
                    """
                ),
                {"stale_before": stale_before},
            )
            or 0
        )
    except Exception:
        db_ok = False

    return {
        "ok": db_ok,
        "db_ok": db_ok,
        "doing_count": doing_count,
        "stale_doing_count": stale_doing_count,
        "config": {
            "stale_doing_sec": settings.stale_doing_sec,
            "task_timeout_sec": settings.task_timeout_sec,
            "startup_grace_sec": settings.startup_grace_sec,
            "cleanup_interval_sec": settings.cleanup_interval_sec,
        },
    }
