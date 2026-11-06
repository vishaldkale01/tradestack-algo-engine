import pytest
from fastapi.testclient import TestClient
from unittest.mock import AsyncMock

from app.main import app
from app.security import validate_api_token

TOKEN = "test-engine-key-" * 4


def test_engine_rejects_missing_wrong_and_unconfigured_credentials(monkeypatch):
    client = TestClient(app)  # No lifespan: do not connect to real databases.
    monkeypatch.delenv("ENGINE_API_TOKEN", raising=False)
    with pytest.raises(RuntimeError):
        validate_api_token()
    assert client.get("/health").status_code == 503
    monkeypatch.setenv("ENGINE_API_TOKEN", TOKEN)
    for headers in ({}, {"X-Engine-Token": "wrong"}):
        assert client.get("/health", headers=headers).status_code == 401
        assert client.post("/stop-trading?user_id=victim", headers=headers).status_code == 401
    assert client.get("/health", headers={"X-Engine-Token": TOKEN}).json() == {"status": "ok", "paper_only": True}
    assert client.get("/openapi.json").status_code == 404


def test_authenticated_paper_command_and_safe_error_response(monkeypatch):
    import app.main as main
    monkeypatch.setenv("ENGINE_API_TOKEN", TOKEN)
    connection = AsyncMock()
    monkeypatch.setattr(main.redis, "from_url", lambda *a, **kw: connection)
    client = TestClient(app)
    headers = {"X-Engine-Token": TOKEN}
    response = client.post("/start-trading", headers=headers, json={
        "user_id": "test_account", "access_token": "test-broker-token", "trade_mode": "PAPER"
    })
    assert response.status_code == 200
    assert "test-broker-token" not in response.text
    connection.publish.assert_awaited_once()
    assert client.post("/start-trading", headers=headers, json={
        "user_id": "test_account", "access_token": "test-broker-token", "trade_mode": "LIVE"
    }).status_code == 422
    connection.publish.side_effect = RuntimeError("redis://private:secret@host")
    response = client.post("/stop-trading?user_id=test_account", headers=headers)
    assert response.status_code == 503
    assert "secret" not in response.text
