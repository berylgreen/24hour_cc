from collections.abc import Callable

import pytest
from fastapi.testclient import TestClient

from app.main import app


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)


@pytest.fixture
def db_session() -> None:
    return None


@pytest.fixture
def task_factory() -> Callable[..., dict]:
    def _factory(**kwargs):
        return kwargs

    return _factory


@pytest.fixture
def stale_doing_task() -> dict:
    return {"status": "doing"}


@pytest.fixture
def seeded_task_with_logs() -> str:
    return "placeholder-task-id"
