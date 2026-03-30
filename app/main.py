from fastapi import FastAPI

from app.config import settings
from app.routers.api import router as api_router

app = FastAPI(title=settings.app_name)
app.include_router(api_router)


@app.get("/healthz")
def healthz() -> dict[str, bool]:
    return {"ok": True}
