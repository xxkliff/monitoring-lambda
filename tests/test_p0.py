from app.service_auth import MCP_TOKEN
from app.restricted_acp import permitted_tools
import pytest


def test_metrics_fail_closed(client, monkeypatch, tmp_path):
    monkeypatch.delenv("METRICS_TOKEN", raising=False)
    monkeypatch.setenv("METRICS_TOKEN_FILE", str(tmp_path/"token"))
    assert client.get("/metrics").status_code == 401
    key = "synthetic-test-credential-" * 2
    path = tmp_path / "token"
    for bad in ("", "short", "not ascii ю"):
        path.write_text(bad)
        assert client.get("/metrics").status_code == 401
    path.write_text(key)
    for header in ("", "Bearer wrong", "Bearer "+MCP_TOKEN, "Basic "+key):
        assert client.get("/metrics",headers={"Authorization":header}).status_code == 401
    pair = ("Authorization","Bearer "+key)
    assert client.get("/metrics", headers=[pair, pair]).status_code == 401
    response = client.get("/metrics", headers=[pair])
    assert response.status_code == 200 and "llm_tokens_total" in response.text
    assert key not in response.text


@pytest.mark.parametrize("url", ["/mcp","/mcp/"])
def test_mcp_not_public(client,url):
    assert client.post(url, json={}).status_code == 404
    assert client.get(url,headers={"Authorization":"Bearer wrong"}).status_code == 404


def test_public_hermes_profile(monkeypatch):
    monkeypatch.delenv("MAI_SYNTHETIC_DEMO",raising=False)
    assert permitted_tools() == {"mcp__mai_agent__read_admissions"}
    monkeypatch.setenv("MAI_SYNTHETIC_DEMO","1")
    assert len(permitted_tools()) == 4


def test_telegram_records_stay_internal(client):
    from uuid import uuid4
    from app.db import SessionLocal
    from app.models import AgentSession

    sid = uuid4()
    with SessionLocal.begin() as db:
        db.add(AgentSession(id=sid, source="telegram", external_id="fixture"))
    assert client.get(f"/chat/sessions/{sid}").status_code == 404
    assert client.delete(f"/chat/sessions/{sid}").status_code == 404


def test_moderation_can_use_mounted_key(monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock, Mock
    from app.detectors import profanity
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "llm_api_key", "fixture")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("HERMES_BASE_URL", "https://api-ai.mai.ru/v1")
    monkeypatch.setenv("HERMES_MODEL", "fixture")
    response = Mock()
    response.json.return_value = {"choices":[{"message":{"content":"[]"}}]}
    post = AsyncMock(return_value=response)
    monkeypatch.setattr(profanity.httpx.AsyncClient, "post", post)
    assert asyncio.run(profanity.ask_mai(["пример"], Mock())) == []
    assert post.call_args.kwargs["headers"]["x-api-key"] == "fixture"
