"""Telegram channel: a thin relay from bot chats to Hermes sessions.

No user accounts exist: a Telegram chat id is only a mapping key to the
chat's agent session (``agent_sessions.external_id``). Text and photos go
to Hermes; the answer is sent back to the chat. Polling lives only here —
the Hermes gateway's Telegram polling is not used.
"""

import asyncio
import base64
import logging
import ssl
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.active_sessions import trackers
from app.config import get_settings
from app.db import SessionLocal
from app.detectors.moderation_manager import moderation_manager
from app.session_budgets import BudgetExceeded
from app.event_logging import Operation, bind_conversation, log_event, log_message
from app.hermes_client import ToolLimitReached
from app.hermes_client import (
    HermesUnavailableError,
    hermes_manager,
    with_image_instruction,
)
from app.models import AgentSession
from app.telegram_checkpoint import read_checkpoint, save_checkpoint

IMAGE_MIME_BY_SUFFIX = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
}


def _telegram_ssl_context() -> ssl.SSLContext:
    return ssl.create_default_context()


class TelegramService:
    def __init__(self) -> None:
        self._task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()

    async def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        token = get_settings().telegram_bot_token
        if not token:
            log_event("telegram.polling.disabled")
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._poll(token), name="mai-agent-telegram-polling")

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    async def _post(self, token: str, method: str, payload: dict[str, Any]) -> dict[str, Any]:
        async with httpx.AsyncClient(
            timeout=60,
            verify=_telegram_ssl_context(),
        ) as client:
            response = await client.post(
                f"https://api.telegram.org/bot{token}/{method}",
                json=payload,
            )
            response.raise_for_status()
            data = response.json()
            if not data.get("ok"):
                raise RuntimeError(f"Telegram API error: {data}")
            return data

    async def _send(self, token: str, chat_id: str, text: str) -> None:
        while text:
            end = min(len(text), 4000)
            if end < len(text):
                split = max(text.rfind("\n", 2000, end), text.rfind(" ", 2000, end))
                if split >= 0:
                    end = split + 1
            await self._post(
                token, "sendMessage", {"chat_id": chat_id, "text": text[:end]}
            )
            text = text[end:]

    async def _process_updates(
        self, token: str, bot_id: str, updates: list[dict[str, Any]],
        offset: int, failed_attempts: int,
    ) -> tuple[int, int]:
        for incoming_update in sorted(updates, key=lambda item: int(item["update_id"])):
            update_id = int(incoming_update["update_id"])
            if update_id < offset:
                continue
            if update_id != offset:
                failed_attempts = 0
            try:
                await self._handle_update(token, incoming_update)
            except Exception:
                failed_attempts += 1
                log_event("telegram.update.failed", logging.WARNING, attempt=failed_attempts)
                if failed_attempts < 3:
                    # Keep the failed update unconfirmed before processing later ones.
                    await asyncio.to_thread(save_checkpoint, bot_id, update_id, failed_attempts)
                    return update_id, failed_attempts
                log_event("telegram.update.dropped", logging.ERROR, attempt=failed_attempts)
            offset, failed_attempts = update_id + 1, 0
            await asyncio.to_thread(save_checkpoint, bot_id, offset, failed_attempts)
        return offset, failed_attempts

    async def _poll(self, token: str) -> None:
        bot_id = token.partition(":")[0]
        async with httpx.AsyncClient(
            timeout=get_settings().telegram_polling_timeout_seconds + 10,
            verify=_telegram_ssl_context(),
        ) as client:
            while not self._stop.is_set():
                try:
                    offset, failed_attempts = await asyncio.to_thread(read_checkpoint, bot_id)
                    response = await client.post(
                        f"https://api.telegram.org/bot{token}/getUpdates",
                        json={
                            "offset": offset,
                            "timeout": get_settings().telegram_polling_timeout_seconds,
                            "allowed_updates": ["message"],
                        },
                    )
                    response.raise_for_status()
                    data = response.json()
                    if not data.get("ok"):
                        log_event("telegram.polling.failed", logging.ERROR, error_code="api_error")
                        await asyncio.sleep(2)
                        continue
                    _, failed_attempts = await self._process_updates(
                        token, bot_id, data.get("result", []), offset, failed_attempts
                    )
                    if failed_attempts:
                        await asyncio.sleep(2)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    log_event("telegram.polling.failed", logging.WARNING, error_code="poll_error")
                    await asyncio.sleep(3)

    # ── session mapping ────────────────────────────────────────────────────

    @staticmethod
    def _find_session(db: Session, chat_id: str) -> AgentSession | None:
        return db.scalar(
            select(AgentSession).where(
                AgentSession.source == "telegram",
                AgentSession.external_id == chat_id,
            )
        )

    async def _ensure_session(self, chat_id: str) -> tuple[str, str] | None:
        """Return (app_session_id, hermes_session_id) for the chat, creating
        them if needed. Returns None when Hermes is unavailable."""
        db = SessionLocal()
        try:
            session = self._find_session(db, chat_id)
            if session is None:
                session = AgentSession(source="telegram", external_id=chat_id)
                db.add(session)
                db.commit()
                db.refresh(session)
            bind_conversation(str(session.id))
            if not session.hermes_session_id:
                try:
                    session.hermes_session_id = await hermes_manager.start_session(str(session.id))
                except HermesUnavailableError:
                    db.delete(session)
                    db.commit()
                    return None
                db.commit()
            return str(session.id), session.hermes_session_id
        finally:
            db.close()

    @staticmethod
    def _rebind_session(app_session_id: str, hermes_session_id: str) -> None:
        with SessionLocal() as db:
            db.execute(
                update(AgentSession)
                .where(AgentSession.id == UUID(app_session_id))
                .values(hermes_session_id=hermes_session_id)
            )
            db.commit()

    # ── update handling ────────────────────────────────────────────────────

    async def _handle_update(self, token: str, update: dict[str, Any]) -> None:
        message = update.get("message") or {}
        chat = message.get("chat") or {}
        chat_id = str(chat.get("id", ""))
        text = str(message.get("text", "")).strip()
        photos = message.get("photo") or []
        if photos:
            caption = str(message.get("caption", "")).strip()
            with log_message("telegram", has_image=True) as operation:
                await self._handle_photo(token, chat_id, photos, caption, operation)
            return
        if message.get("animation") and chat_id:
            await self._send(token, chat_id, "GIF не поддерживается. Пришлите фото.")
            return
        if message.get("document") and chat_id:
            await self._send(
                token, chat_id, "Пока поддерживаются только текст и изображения."
            )
            return
        if not chat_id or not text:
            return

        if text.startswith("/start"):
            await self._start_chat(token, chat_id)
            return
        if text.startswith("/help"):
            await self._send(
                token,
                chat_id,
                "Команды:\n/start — начать работу\n/new — начать новый чат (с чистым контекстом)\n/help — эта справка\n\n"
                "Напишите вопрос текстом или отправьте фото — его проанализирует агент.",
            )
            return
        if text.startswith("/new"):
            await self._new_chat(token, chat_id)
            return
        with log_message("telegram", has_image=False) as operation:
            await self._answer_user_message(token, chat_id, text, operation)

    async def _start_chat(self, token: str, chat_id: str) -> None:
        db = SessionLocal()
        try:
            existed = self._find_session(db, chat_id) is not None
        finally:
            db.close()
        if await self._ensure_session(chat_id) is None:
            await self._send(token, chat_id, "Агент временно недоступен: попробуйте позже.")
            return
        if not existed:
            await self._send(
                token, chat_id,
                "Чат создан. Напишите вопрос — ответит агент МАИ.",
            )
        else:
            await self._send(token, chat_id, "MAI-Agent готов к работе. Напишите вопрос.")

    async def _new_chat(self, token: str, chat_id: str) -> None:
        with SessionLocal() as db:
            session = self._find_session(db, chat_id)
            if session is None:
                session = AgentSession(source="telegram", external_id=chat_id)
                db.add(session)
                db.commit()
                db.refresh(session)
            try:
                # reset_session opens a FRESH Hermes session and terminates
                # the previous live process; start_session would keep the
                # running process (and its context) when one already exists.
                fresh_id = await hermes_manager.reset_session(str(session.id))
                db.refresh(session, with_for_update=True)
                session.hermes_session_id = fresh_id
                moderation_manager.reset(session)
                session.total_tokens = 0
            except HermesUnavailableError as exc:
                db.commit()
                await self._send(token, chat_id, f"Агент временно недоступен: {exc}")
                return
            sid = str(session.id)
            db.commit()
        await trackers["telegram"].update("remove", sid)
        await self._send(token, chat_id, "Новый чат начат. Напишите вопрос.")

    async def _download_file(self, token: str, file_id: str) -> tuple[str, bytes] | None:
        if not file_id:
            return None
        file_info = await self._post(token, "getFile", {"file_id": file_id})
        path = str(file_info.get("result", {}).get("file_path", "")).strip()
        if not path:
            return None
        async with httpx.AsyncClient(timeout=60, verify=_telegram_ssl_context()) as client:
            response = await client.get(f"https://api.telegram.org/file/bot{token}/{path}")
            response.raise_for_status()
            return path, response.content

    async def _handle_photo(
        self, token: str, chat_id: str, photos: list[dict[str, Any]], caption: str,
        operation: Operation,
    ) -> None:
        if not chat_id or not photos:
            operation.error_code = "invalid_photo_update"
            return
        largest = max(photos, key=lambda item: int(item.get("file_size", 0)))
        if int(largest.get("file_size") or 0) > get_settings().max_image_size_bytes:
            operation.error_code = "image_too_large"
            await self._send(token, chat_id, "Изображение слишком большое.")
            return
        downloaded = await self._download_file(token, str(largest.get("file_id", "")))
        if downloaded is None:
            operation.error_code = "image_unavailable"
            await self._send(token, chat_id, "Не удалось получить изображение.")
            return
        file_path, content = downloaded
        filename = Path(file_path).name[:255]
        mime = IMAGE_MIME_BY_SUFFIX.get(Path(filename).suffix.lower(), "image/jpeg")
        if filename.lower().endswith(".gif") or content.startswith((b"GIF87a", b"GIF89a")):
            operation.error_code = "unsupported_image_type"
            await self._send(token, chat_id, "GIF не поддерживается. Пришлите фото.")
            return
        content_blocks = {
            "data": base64.b64encode(content).decode("ascii"),
            "mime_type": mime,
        }
        await self._answer_user_message(
            token, chat_id, caption or "Проанализируй прикрепленное изображение.",
            operation,
            content_blocks=content_blocks,
        )

    async def _answer_user_message(
        self,
        token: str,
        chat_id: str,
        text: str,
        operation: Operation,
        content_blocks: dict[str, str] | None = None,
    ) -> None:
        session_ids = await self._ensure_session(chat_id)
        if session_ids is None:
            operation.error_code = "hermes_unavailable"
            await self._send(token, chat_id, "Агент временно недоступен: попробуйте позже.")
            return
        app_session_id, hermes_session_id = session_ids
        decision = await moderation_manager.check("telegram", app_session_id, text)
        if decision.action == "rate_limited":
            operation.error_code = "rate_limited"
            await self._send(token, chat_id, f"Слишком много сообщений. Повторите через {decision.retry_after} сек.")
            return
        if decision.action == "terminate":
            operation.error_code = "session_terminated"
            await self._send(token, chat_id, "Чат закрыт за нарушения. Начните новый командой /new.")
            return
        prompt_text = with_image_instruction(text) if content_blocks is not None else text
        try:
            response, used_hermes_session_id = await hermes_manager.prompt(
                app_session_id,
                hermes_session_id,
                prompt_text,
                content_blocks=content_blocks,
            )
        except ToolLimitReached as exc:
            operation.error_code = "tool_limit"
            await self._send(token, chat_id, decision.warning + str(exc))
            return
        except BudgetExceeded as exc:
            operation.error_code = "token_budget_exceeded"
            await self._send(token, chat_id, decision.warning + str(exc))
            return
        except HermesUnavailableError as exc:
            operation.error_code = "hermes_unavailable"
            await self._send(token, chat_id, decision.warning + f"Агент временно недоступен: {exc}")
            return
        if used_hermes_session_id and used_hermes_session_id != hermes_session_id:
            self._rebind_session(app_session_id, used_hermes_session_id)
        if not response:
            operation.error_code = "empty_reply"
            await self._send(token, chat_id, decision.warning + "Hermes вернул пустой ответ.")
            return
        await self._send(token, chat_id, decision.warning + response)


telegram_service = TelegramService()
