"""Telegram channel tests: session mapping and text-only relay.

Mocked: the Telegram Bot API network and the Hermes ACP layer
(``hermes_manager``). The DB is the real test database.
"""
from types import SimpleNamespace

import pytest
from app.hermes_client import hermes_manager
from app import telegram_service as tg_module
from app.models import AgentSession
from app.db import SessionLocal


class FakeBotAPI:
    """Record Bot API calls."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.sent: list[str] = []

    async def post(self, token: str, method: str, payload: dict) -> dict:
        self.calls.append((method, payload))
        if method == "sendMessage":
            self.sent.append(payload["text"])
        return {"ok": True}


def _install_fake_bot(monkeypatch, fake: FakeBotAPI):
    async def fake_post(token, method, payload):
        return await fake.post(token, method, payload)

    monkeypatch.setattr(tg_module.telegram_service, "_post", fake_post)


def _mock_hermes(monkeypatch, hermes_session_id="hermes-tg-1"):
    state = {"started": [], "prompts": [], "resets": []}

    async def fake_start(session_id):
        state["started"].append(session_id)
        return f"{hermes_session_id}-{len(state['started'])}"

    async def fake_reset(session_id):
        state["resets"].append(session_id)
        return f"{hermes_session_id}-reset{len(state['resets'])}"

    async def fake_prompt(session_id, hermes_session_id, text):
        state["prompts"].append((session_id, hermes_session_id, text))
        return "отвечу", hermes_session_id

    monkeypatch.setattr(hermes_manager, "start_session", fake_start)
    monkeypatch.setattr(hermes_manager, "reset_session", fake_reset)
    monkeypatch.setattr(hermes_manager, "prompt", fake_prompt)
    return state


def _update(update_id: int, chat_id: int, text: str | None = None):
    message: dict = {"chat": {"id": chat_id}, "message_id": update_id}
    if text is not None:
        message["text"] = text
    return {"update_id": update_id, "message": message}


def _telegram_sessions(chat_id: int | None = None) -> list[AgentSession]:
    from sqlalchemy import select

    with SessionLocal() as db:
        query = select(AgentSession).where(AgentSession.source == "telegram")
        if chat_id is not None:
            query = query.where(AgentSession.external_id == str(chat_id))
        return list(db.scalars(query))


def test_start_creates_session_and_greets(client, monkeypatch):
    state = _mock_hermes(monkeypatch)
    fake = FakeBotAPI()
    _install_fake_bot(monkeypatch, fake)

    import asyncio

    asyncio.run(tg_module.telegram_service._handle_update("token", _update(1, 777, "/start")))

    sessions = _telegram_sessions(777)
    assert len(sessions) == 1
    assert sessions[0].hermes_session_id == "hermes-tg-1-1"
    assert fake.sent == ["Чат создан. Напишите вопрос — ответит агент МАИ."]
    # Second /start does not create a second session.
    asyncio.run(tg_module.telegram_service._handle_update("token", _update(2, 777, "/start")))
    assert len(_telegram_sessions(777)) == 1
    assert fake.sent[-1] == "MAI-Agent готов к работе. Напишите вопрос."


def test_text_message_auto_creates_session_and_replies(client, monkeypatch):
    state = _mock_hermes(monkeypatch)
    fake = FakeBotAPI()
    _install_fake_bot(monkeypatch, fake)
    import asyncio

    asyncio.run(
        tg_module.telegram_service._handle_update("token", _update(1, 42, "Привет, МАИ"))
    )

    sessions = _telegram_sessions(42)
    assert len(sessions) == 1
    session = sessions[0]
    assert state["started"] == [str(session.id)]
    (app_session_id, hermes_session_id, text) = state["prompts"][0]
    assert app_session_id == str(session.id)
    assert hermes_session_id == session.hermes_session_id
    assert text == "Привет, МАИ"
    assert fake.sent == ["отвечу"]


def test_two_chats_get_separate_sessions(client, monkeypatch):
    state = _mock_hermes(monkeypatch)
    fake = FakeBotAPI()
    _install_fake_bot(monkeypatch, fake)
    import asyncio

    asyncio.run(tg_module.telegram_service._handle_update("token", _update(1, 100, "a")))
    asyncio.run(tg_module.telegram_service._handle_update("token", _update(2, 200, "b")))

    first = _telegram_sessions(100)
    second = _telegram_sessions(200)
    assert len(first) == 1 and len(second) == 1
    assert first[0].id != second[0].id
    # Prompts were routed to their own session ids.
    session_ids = {prompt[0] for prompt in state["prompts"]}
    assert session_ids == {str(first[0].id), str(second[0].id)}


def test_new_command_rebinds_hermes_session(client, monkeypatch):
    state = _mock_hermes(monkeypatch)
    fake = FakeBotAPI()
    _install_fake_bot(monkeypatch, fake)
    import asyncio

    asyncio.run(tg_module.telegram_service._handle_update("token", _update(1, 300, "hello")))
    old_hermes_id = _telegram_sessions(300)[0].hermes_session_id
    asyncio.run(tg_module.telegram_service._handle_update("token", _update(2, 300, "/new")))
    new_hermes_id = _telegram_sessions(300)[0].hermes_session_id
    assert new_hermes_id != old_hermes_id
    assert len(_telegram_sessions(300)) == 1
    assert "Новый чат начат" in fake.sent[-1]
    # /new goes through reset_session (fresh Hermes session), not start_session.
    assert state["resets"] == [str(_telegram_sessions(300)[0].id)]


def test_new_command_routes_next_message_to_new_session(client, monkeypatch):
    state = _mock_hermes(monkeypatch)
    fake = FakeBotAPI()
    _install_fake_bot(monkeypatch, fake)
    import asyncio

    asyncio.run(tg_module.telegram_service._handle_update("token", _update(1, 310, "hello")))
    first_hermes_id = _telegram_sessions(310)[0].hermes_session_id
    asyncio.run(tg_module.telegram_service._handle_update("token", _update(2, 310, "/new")))
    second_hermes_id = _telegram_sessions(310)[0].hermes_session_id
    assert second_hermes_id != first_hermes_id
    asyncio.run(tg_module.telegram_service._handle_update("token", _update(3, 310, "world")))

    # The message after /new is prompted into the NEW Hermes session; the old
    # session receives nothing after the reset.
    assert [prompt[1] for prompt in state["prompts"]] == [first_hermes_id, second_hermes_id]
    assert [prompt[2] for prompt in state["prompts"]] == ["hello", "world"]


def test_new_command_binding_persists_in_db(client, monkeypatch):
    state = _mock_hermes(monkeypatch)
    fake = FakeBotAPI()
    _install_fake_bot(monkeypatch, fake)
    import asyncio

    asyncio.run(tg_module.telegram_service._handle_update("token", _update(1, 320, "hello")))
    asyncio.run(tg_module.telegram_service._handle_update("token", _update(2, 320, "/new")))

    # Read back through a fresh session: this is what the backend sees after
    # a restart (the binding lives in agent_sessions, not in process memory).
    assert _telegram_sessions(320)[0].hermes_session_id == "hermes-tg-1-reset1"
    assert state["prompts"][0][1] == "hermes-tg-1-1"
    assert len(_telegram_sessions(320)) == 1


def test_new_command_twice_creates_another_session(client, monkeypatch):
    state = _mock_hermes(monkeypatch)
    fake = FakeBotAPI()
    _install_fake_bot(monkeypatch, fake)
    import asyncio

    asyncio.run(tg_module.telegram_service._handle_update("token", _update(1, 330, "hello")))
    first = _telegram_sessions(330)[0].hermes_session_id
    asyncio.run(tg_module.telegram_service._handle_update("token", _update(2, 330, "/new")))
    second = _telegram_sessions(330)[0].hermes_session_id
    asyncio.run(tg_module.telegram_service._handle_update("token", _update(3, 330, "/new")))
    third = _telegram_sessions(330)[0].hermes_session_id
    assert len({first, second, third}) == 3
    assert len(_telegram_sessions(330)) == 1


def test_new_command_without_prior_session(client, monkeypatch):
    state = _mock_hermes(monkeypatch)
    fake = FakeBotAPI()
    _install_fake_bot(monkeypatch, fake)
    import asyncio

    # /new as the very first message: the session row is created and bound
    # to a fresh Hermes session.
    asyncio.run(tg_module.telegram_service._handle_update("token", _update(1, 340, "/new")))

    sessions = _telegram_sessions(340)
    assert len(sessions) == 1
    assert sessions[0].hermes_session_id == "hermes-tg-1-reset1"
    assert "Новый чат начат" in fake.sent[-1]
    assert state["started"] == []


def test_new_command_end_to_end_with_real_manager(client, monkeypatch):
    """Real HermesClientManager (fake ACP layer) + real telegram service:
    /new must open a NEW Hermes session and route the next message there."""
    import asyncio
    from app import hermes_client

    processes, connections = [], []
    counter = {"n": 0}
    fake = FakeBotAPI()

    class FakeProcess:
        returncode = None

        def terminate(self):
            self.returncode = 0

        async def wait(self):
            return self.returncode

    class FakeConnection:
        def __init__(self, callbacks):
            counter["n"] += 1
            self.number = counter["n"]
            self.closed = False
            self.prompts = []
            self._callbacks = callbacks

        async def initialize(self, **kwargs):
            return None

        async def new_session(self, **kwargs):
            return SimpleNamespace(session_id=f"hermes-real-{self.number}")

        async def prompt(self, **kwargs):
            self.prompts.append(kwargs["prompt"][0].text)
            return SimpleNamespace(stop_reason="end_turn")

        async def close(self):
            self.closed = True

    async def spawn(*args, **kwargs):
        process = FakeProcess()
        process.stdin = object()
        process.stdout = object()
        processes.append(process)
        return process

    def connect(callbacks, *args, **kwargs):
        connection = FakeConnection(callbacks)
        connections.append(connection)
        return connection

    monkeypatch.setattr(hermes_client.asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(hermes_client, "connect_to_agent", connect)
    _install_fake_bot(monkeypatch, fake)
    try:
        service = tg_module.telegram_service
        asyncio.run(service._handle_update("token", _update(1, 500, "hello")))
        first_hermes_id = _telegram_sessions(500)[0].hermes_session_id
        asyncio.run(service._handle_update("token", _update(2, 500, "/new")))
        second_hermes_id = _telegram_sessions(500)[0].hermes_session_id
        asyncio.run(service._handle_update("token", _update(3, 500, "world")))
        # Capture the live state before the cleanup closes everything.
        first_closed, second_closed = connections[0].closed, connections[1].closed
        first_prompts, second_prompts = list(connections[0].prompts), list(connections[1].prompts)
    finally:
        import asyncio as _asyncio

        _asyncio.run(hermes_manager.close_all())

    assert second_hermes_id != first_hermes_id
    # The old process/connection were terminated, the new one served the chat.
    assert first_closed is True
    assert second_closed is False
    assert first_prompts == ["hello"]
    assert second_prompts == ["world"]
    # The next message landed in the NEW Hermes session.
    assert second_hermes_id == f"hermes-real-{connections[1].number}"
    assert first_hermes_id == f"hermes-real-{connections[0].number}"


@pytest.mark.parametrize("field", [
    "photo", "document", "animation", "sticker", "audio", "voice", "video",
    "video_note", "paid_media", "story", "contact", "location", "live_photo",
])
def test_reject_media_before_download_or_session(client, monkeypatch, field):
    import asyncio

    state = _mock_hermes(monkeypatch)
    fake = FakeBotAPI()
    _install_fake_bot(monkeypatch, fake)
    item = {"file_id": "demo"}
    message = {"chat": {"id": 42}, field: [item] if field == "photo" else item,
               "caption": "/start"}
    asyncio.run(tg_module.telegram_service._handle_update("token", {"message": message}))
    assert [method for method, _ in fake.calls] == ["sendMessage"]
    assert "Вложения не поддерживаются" in fake.sent[0]
    assert not state["started"] and not state["prompts"]
    assert not _telegram_sessions(42)
