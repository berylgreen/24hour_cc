from fastapi.testclient import TestClient
from app.main import app

client = TestClient(app)


def test_healthz_exists():
    r = client.get("/healthz")
    assert r.status_code == 200
