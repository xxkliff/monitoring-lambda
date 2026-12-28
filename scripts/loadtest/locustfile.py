"""Locust load test suite for MAI-Agent and its monitoring stack.

Profiles (target users / messages per second):
  - normal:   50 users  (~2 msg/s)
  - elevated: 200 users (~10 msg/s)
  - peak:     500 users (~25 msg/s)
  - stress:   1000 users (~50 msg/s)
  - extreme:  2000 users (~100 msg/s)
"""
import random
from locust import HttpUser, between, task

APPLICANT_PROMPTS = (
    "Какие экзамены ЕГЭ нужны на программную инженерию в МАИ?",
    "Когда заканчивается приём документов на бюджет?",
    "Какие индивидуальные достижения дают дополнительные баллы?",
    "Есть ли общежитие для иногородних первокурсников?",
    "Как подать согласие на зачисление?",
)


class ApplicantUser(HttpUser):
    weight = 9
    wait_time = between(15, 30)

    def on_start(self) -> None:
        resp = self.client.post("/chat/sessions", json={"source": "web"}, name="POST /chat/sessions")
        self.session_id = resp.json().get("id") if resp.status_code == 201 else None

    @task(5)
    def send_question(self) -> None:
        if not self.session_id:
            self.on_start()
            return
        with self.client.post(
            f"/chat/sessions/{self.session_id}/messages",
            json={"content": random.choice(APPLICANT_PROMPTS)},
            name="POST /chat/sessions/{id}/messages",
            catch_response=True,
        ) as resp:
            if resp.status_code in (200, 429):
                resp.success()

    @task(1)
    def check_history(self) -> None:
        if not self.session_id:
            return
        self.client.get(
            f"/chat/sessions/{self.session_id}/messages",
            name="GET /chat/sessions/{id}/messages",
        )


class BurstSpamUser(HttpUser):
    weight = 1
    wait_time = between(0.2, 0.5)

    def on_start(self) -> None:
        resp = self.client.post("/chat/sessions", json={"source": "web"}, name="POST /chat/sessions (burst)")
        self.session_id = resp.json().get("id") if resp.status_code == 201 else None

    @task
    def send_burst(self) -> None:
        if not self.session_id:
            return
        with self.client.post(
            f"/chat/sessions/{self.session_id}/messages",
            json={"content": "Уточните сроки приёма документов"},
            name="POST /chat/sessions/{id}/messages (burst)",
            catch_response=True,
        ) as resp:
            if resp.status_code in (200, 403, 429):
                resp.success()
