from __future__ import annotations

from fastapi.testclient import TestClient

from app.assistant.contracts import (
    ConversationCommand,
    TaskCreateCommand,
    TaskQueryCommand,
)
from app.assistant.provider import ProviderResponseError
from app.db import SessionLocal
from app.main import app
from app.models import AssistantMessage
from app.routers.assistant import get_assistant_provider


class RouteProvider:
    def __init__(self):
        self.command = TaskQueryCommand()

    def interpret(self, messages, *, today, timezone, **_context):
        return self.command


def test_assistant_uses_same_global_panel_on_regular_and_legacy_pages():
    with TestClient(app) as client:
        home = client.get("/")
        legacy = client.get("/web/assistente")

    assert home.status_code == legacy.status_code == 200
    assert legacy.headers.get("cache-control") == "no-store"
    for response in (home, legacy):
        html = response.text
        assert "Falar com o assistente" in html
        assert "Somente neste computador" not in html
        assert 'aria-controls="assistant-panel"' in html
        assert html.count('id="assistant-panel"') == 1
        for element_id in ("assistant-message", "assistant-send", "voice-start", "voice-stop",
                           "voice-repeat", "voice-end", "assistant-retry", "voice-level",
                           "voice-transcript-review", "voice-transcript-send"):
            assert html.count(f'id="{element_id}"') == 1
        assert html.count('src="/assets/assistant_panel.js') == 1
        assert 'href="/web/assistente" aria-label="Assistente"' not in html
    assert "data-assistant-auto-open" not in home.text
    assert "data-assistant-auto-open" in legacy.text


def test_assistant_api_retry_reuses_request_and_updates_existing_reply():
    class RetryProvider:
        calls = 0

        def interpret(self, messages, *, today, timezone, **_context):
            self.calls += 1
            if self.calls == 1:
                raise ProviderResponseError("invalid structure")
            return ConversationCommand(message="Retomei a solicitação.")

    provider = RetryProvider()
    app.dependency_overrides[get_assistant_provider] = lambda: provider
    try:
        with TestClient(app) as client:
            first = client.post("/api/assistant/messages", json={
                "message": "Oi", "request_id": "route-retry-1",
            })
            second = client.post("/api/assistant/messages", json={
                "message": "Oi", "request_id": "route-retry-1", "retry": True,
            })
    finally:
        app.dependency_overrides.clear()

    assert first.status_code == second.status_code == 200
    assert first.json()["retryable"] is True
    assert second.json()["message"] == "Retomei a solicitação."
    with SessionLocal() as db:
        assert db.query(AssistantMessage).count() == 2


def test_voice_request_history_returns_transcription_as_normal_user_message():
    provider = RouteProvider()
    app.dependency_overrides[get_assistant_provider] = lambda: provider
    try:
        with TestClient(app) as client:
            reply = client.post("/api/assistant/messages", json={
                "message": "transcrição sigilosa de teste",
                "request_id": "route-voice-hidden-transcript-1",
                "source": "voice",
            })
            assert reply.status_code == 200
            history = client.get(f"/api/assistant/conversations/{reply.json()['conversation_id']}")
    finally:
        app.dependency_overrides.clear()

    assert history.status_code == 200
    voice_message = history.json()["messages"][0]
    assert voice_message["content"] == "transcrição sigilosa de teste"
    assert history.text.count("transcrição sigilosa de teste") == 1
    assert voice_message["details"]["source"] == "voice"


def test_assistant_api_creates_preview_then_idempotent_task():
    provider = RouteProvider()
    provider.command = TaskCreateCommand(title="Revisar proposta")
    app.dependency_overrides[get_assistant_provider] = lambda: provider
    try:
        with TestClient(app) as client:
            preview = client.post(
                "/api/assistant/messages",
                json={
                    "message": "Crie a tarefa revisar proposta",
                    "request_id": "route-create-1",
                },
            )
            assert preview.status_code == 200
            payload = preview.json()
            assert payload["kind"] == "confirmation"

            first = client.post(
                f"/api/assistant/actions/{payload['action_id']}/confirm",
                json={"confirmation_token": payload["confirmation_token"]},
            )
            repeated = client.post(
                f"/api/assistant/actions/{payload['action_id']}/confirm",
                json={"confirmation_token": payload["confirmation_token"]},
            )
    finally:
        app.dependency_overrides.clear()

    assert first.status_code == 200
    assert repeated.status_code == 200
    assert first.json()["task_id"] == repeated.json()["task_id"]
    assert first.json()["task_url"].startswith("/web/board/")


def test_conversation_history_endpoint_returns_messages():
    provider = RouteProvider()
    app.dependency_overrides[get_assistant_provider] = lambda: provider
    try:
        with TestClient(app) as client:
            sent = client.post(
                "/api/assistant/messages",
                json={
                    "message": "Mostre minhas tarefas",
                    "request_id": "route-history-1",
                },
            )
            conversation_id = sent.json()["conversation_id"]
            history = client.get(f"/api/assistant/conversations/{conversation_id}")
    finally:
        app.dependency_overrides.clear()

    assert history.status_code == 200
    assert [item["role"] for item in history.json()["messages"]] == [
        "user",
        "assistant",
    ]


def test_assistant_api_returns_a_natural_structured_conversation_reply():
    provider = RouteProvider()
    provider.command = ConversationCommand(message="Olá! Posso consultar tarefas e preparar uma nova tarefa com você.")
    app.dependency_overrides[get_assistant_provider] = lambda: provider
    try:
        with TestClient(app) as client:
            response = client.post(
                "/api/assistant/messages",
                json={"message": "Oi", "request_id": "route-talk-1"},
            )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    assert response.json()["kind"] == "text"
    assert response.json()["message"].startswith("Olá")
    assert response.json()["task_id"] is None


def test_conversation_history_never_exposes_confirmation_credentials():
    provider = RouteProvider()
    provider.command = TaskCreateCommand(title="Revisar credenciais")
    app.dependency_overrides[get_assistant_provider] = lambda: provider
    try:
        with TestClient(app) as client:
            preview = client.post(
                "/api/assistant/messages",
                json={"message": "Crie uma tarefa", "request_id": "route-secret-1"},
            )
            payload = preview.json()
            history = client.get(f"/api/assistant/conversations/{payload['conversation_id']}")
    finally:
        app.dependency_overrides.clear()

    assert preview.status_code == 200
    assert payload["confirmation_token"]
    assert history.status_code == 200
    serialized_history = history.text
    assert "confirmation_token" not in serialized_history
    assert payload["confirmation_token"] not in serialized_history
