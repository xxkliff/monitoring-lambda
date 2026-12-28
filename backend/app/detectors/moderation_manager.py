"""Проверка сообщений в веб-чате и Telegram."""

from dataclasses import dataclass
from functools import partial
from uuid import UUID

from app import metrics
from app.active_sessions import trackers
from app.event_logging import report_incident
from app.db import SessionLocal
from app.detectors.warn_counter import WarnCounter
from app.hermes_client import hermes_manager
from app.models import AgentSession
from app.performance import measure_detector


@dataclass(frozen=True)
class Decision:
    action: str
    score: int
    retry_after: int = 0

    @property
    def warning(self) -> str:
        if self.action != "warn":
            return ""
        return (
            f"Предупреждение. Баллы за нарушения — {self.score}. "
            f"При достижении {WarnCounter.ban_limit} баллов чат будет закрыт.\n\n"
        )


class ModerationManager:
    SPAM_POINTS = 3
    PROFANITY_POINTS = 1

    @staticmethod
    def reset(session: AgentSession) -> None:
        # /new сохраняет UUID Telegram, но начинает отдельный диалог.
        session.moderation_epoch += 1
        session.moderation_score = 0
        session.moderation_warned = False

    @measure_detector
    async def check(self, channel: str, session_id: str, text: str) -> Decision:
        return await self._apply(channel, UUID(session_id), text=text)

    async def _apply(
        self, channel: str, sid: UUID, *, text: str = "", epoch: int | None = None
    ) -> Decision:
        spam = False
        expected_epoch = epoch
        if epoch is None:
            # Never hold a DB connection or row lock across the Redis round trip.
            with SessionLocal() as db:
                current = db.get(AgentSession, sid)
                if current is None:
                    return Decision("terminate", 0)
                expected_epoch = current.moderation_epoch
                score = current.moderation_score
                if WarnCounter(score, current.moderation_warned).terminated:
                    return Decision("terminate", score)
            spam, retry_after = await metrics.record_message(channel, f"{sid}:{expected_epoch}")
            if retry_after:
                return Decision("rate_limited", score, retry_after)

        # Блокируем строку только на время обновления. Внутри транзакции нет await.
        with SessionLocal.begin() as db:
            session = db.get(AgentSession, sid, with_for_update=True)
            if session is None or expected_epoch != session.moderation_epoch:
                return Decision("terminate", 0)
            counter = WarnCounter(session.moderation_score, session.moderation_warned)
            if counter.terminated:
                return Decision("terminate", counter.score)

            profanity = epoch is not None
            if epoch is None:
                if spam:
                    counter.add_points(self.SPAM_POINTS)
                if not counter.terminated:
                    # Для локального совпадения начисляем сразу. Для модели — в callback.
                    on_match = partial(self._apply, channel, sid, epoch=session.moderation_epoch)
                    profanity = metrics.monitor_text(channel, text, on_match)
            if profanity:
                counter.add_points(self.PROFANITY_POINTS)

            action = counter.check_status()
            # Асинхронное предупреждение показываем при следующем запросе.
            if action == "warn" and epoch is None:
                counter.warned = True
            session.moderation_score = counter.score
            session.moderation_warned = counter.warned

        # Publish only after a successful transaction.
        if counter.terminated:
            await trackers[channel].update("remove", str(sid))
        elif epoch is None:
            # A delayed classifier result is not a new user message.
            await trackers[channel].update("touch", str(sid))

        if spam:
            report_incident("security.spam.detected", "spam", "medium",
                            points=self.SPAM_POINTS, score=counter.score)
        if profanity:
            report_incident("security.profanity.detected", "profanity", "low",
                            points=self.PROFANITY_POINTS, score=counter.score)
        if counter.terminated or (action == "warn" and epoch is None):
            if counter.terminated:
                report_incident("security.session.terminated", "moderation", "high",
                                score=counter.score, threshold=counter.ban_limit)
            else:
                report_incident("security.session.warned", "moderation", "medium",
                                score=counter.score, threshold=counter.warn_limit)
            metrics.ACTIONS.labels(channel=channel, action=action).inc()
        if counter.terminated:
            await hermes_manager.close_session(str(sid))
        return Decision(action, counter.score)


moderation_manager = ModerationManager()
