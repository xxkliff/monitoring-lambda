"""Sessionless chat API: sessions are the only unit of user context.

The Hermes ACP layer (``hermes_manager``) is mocked; the database is real.
"""
from types import SimpleNamespace
from uuid import UUID

import pytest
from app import hermes_client
from app.hermes_client import hermes_manager


def _mock_hermes(monkeypatch, hermes_session_id="hermes-abc-123"):
    """Install a scripted hermes_manager: start_session / prompt / history."""
    state = {"hermes_session_id": hermes_session_id, "closed": []}

    async def fake_start(session_id):
        return state["hermes_session_id"]

    async def fake_prompt(session_id, hermes_session_id, text):
        return f"answered:{text}", state["hermes_session_id"]

    async def fake_history(session_id, hermes_session_id):
        if hermes_session_id is None:
            return []
        return [
            {"role": "user", "content": "first"},
            {"role": "assistant", "content": "answered:first"},
        ]

    async def fake_close(session_id):
        state["closed"].append(session_id)

    monkeypatch.setattr(hermes_manager, "start_session", fake_start)
    monkeypatch.setattr(hermes_manager, "prompt", fake_prompt)
    monkeypatch.setattr(hermes_manager, "history", fake_history)
    monkeypatch.setattr(hermes_manager, "close_session", fake_close)
    return state


def test_create_session_returns_uuid_and_hermes_id(client, monkeypatch):
    _mock_hermes(monkeypatch)
    response = client.post("/chat/sessions", json={})
    assert response.status_code == 201
    body = response.json()
    UUID(body["id"])  # raises if not a UUID
    assert body["source"] == "web"
    assert body["hermes_session_id"] == "hermes-abc-123"


def test_get_session_and_404(client, monkeypatch):
    state = _mock_hermes(monkeypatch)
    session_id = client.post("/chat/sessions", json={}).json()["id"]
    got = client.get(f"/chat/sessions/{session_id}")
    assert got.status_code == 200
    assert got.json()["id"] == session_id
    assert client.get("/chat/sessions/00000000-0000-0000-0000-000000000000").status_code == 404


def test_send_message_replies_and_history_is_served(client, monkeypatch):
    _mock_hermes(monkeypatch)
    session_id = client.post("/chat/sessions", json={}).json()["id"]

    sent = client.post(
        f"/chat/sessions/{session_id}/messages", json={"content": "привет"}
    )
    assert sent.status_code == 200
    assert sent.json() == {"role": "assistant", "content": "answered:привет"}

    history = client.get(f"/chat/sessions/{session_id}/messages")
    assert history.status_code == 200
    assert history.json() == [
        {"role": "user", "content": "first"},
        {"role": "assistant", "content": "answered:first"},
    ]


def test_text_only_web_chat(client, monkeypatch):
    from unittest.mock import AsyncMock

    _mock_hermes(monkeypatch)
    prompt = AsyncMock()
    monkeypatch.setattr(hermes_manager, "prompt", prompt)
    sid = client.post("/chat/sessions", json={}).json()["id"]
    path = f"/chat/sessions/{sid}/messages"
    for field in ("image", "file", "attachments", "document"):
        data = {field: {"data": "AAAA", "mime_type": "image/png"}}
        response = client.post(path, json={"content": "test", **data})
        assert response.status_code == 422
        assert "AAAA" not in response.text
        assert client.post("/chat/sessions", json=data).status_code == 422
    assert client.post(path, files={"file": ("test.pdf", b"%PDF")}).status_code == 415
    for mime in ("image/png", "application/pdf", "application/octet-stream"):
        response = client.post(path, content=b"\x89PNG\xff", headers={"content-type": mime})
        assert response.status_code == 415
    assert client.post(path, json={"image": {}}).status_code == 422
    prompt.assert_not_awaited()


def test_delete_session(client, monkeypatch):
    state = _mock_hermes(monkeypatch)
    session_id = client.post("/chat/sessions", json={}).json()["id"]
    assert client.delete(f"/chat/sessions/{session_id}").status_code == 204
    assert client.get(f"/chat/sessions/{session_id}").status_code == 404
    assert state["closed"] == [session_id]


def test_browser_cannot_bind_telegram_sessions(client, monkeypatch):
    _mock_hermes(monkeypatch)
    assert client.post("/chat/sessions", json={"source": "telegram", "external_id": "42"}).status_code == 422
    assert client.post("/chat/sessions", json={"external_id": "42"}).status_code == 422


def test_two_sessions_are_isolated(client, monkeypatch):
    seen = {"prompts": []}

    async def fake_start(session_id):
        return f"hermes-{session_id[:8]}"

    async def fake_prompt(session_id, hermes_session_id, text):
        seen["prompts"].append((session_id, text))
        return f"answer-{session_id[:8]}", hermes_session_id

    monkeypatch.setattr(hermes_manager, "start_session", fake_start)
    monkeypatch.setattr(hermes_manager, "prompt", fake_prompt)
    first = client.post("/chat/sessions", json={}).json()
    second = client.post("/chat/sessions", json={}).json()
    assert first["id"] != second["id"]
    client.post(f"/chat/sessions/{first['id']}/messages", json={"content": "a"})
    client.post(f"/chat/sessions/{second['id']}/messages", json={"content": "b"})
    assert [item[1] for item in seen["prompts"]] == ["a", "b"]
    # Each prompt went to its own session id — contexts cannot mix.
    assert len({item[0] for item in seen["prompts"]}) == 2


def test_chat_releases_connection_before_model_and_persists_new_binding(client, monkeypatch):
    from app.routers import chat

    _mock_hermes(monkeypatch)
    path = "/chat/sessions/" + client.post("/chat/sessions", json={}).json()["id"]
    original = chat._session_or_404
    sessions = []

    def lookup(db, sid):
        sessions.append(db)
        return original(db, sid)

    async def prompt(sid, hid, text):
        assert not sessions[-1].in_transaction()
        return "ok", "replacement"

    monkeypatch.setattr(chat, "_session_or_404", lookup)
    monkeypatch.setattr(hermes_manager, "prompt", prompt)
    assert client.post(path + "/messages", json={"content": "test"}).status_code == 200
    assert client.get(path).json()["hermes_session_id"] == "replacement"
