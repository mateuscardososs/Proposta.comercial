import re
from datetime import datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app
from app.models import Client, EmailSyncState, InboxEmail, Lancamento, ServiceCall, Task


def test_today_is_home_and_shell_has_keyboard_navigation(db):
    with TestClient(app, follow_redirects=False) as client:
        response = client.get("/")

    assert response.status_code == 200
    assert "Precisa de atenção" in response.text
    assert 'href="#mainContent"' in response.text
    assert 'aria-label="Navegação principal"' in response.text
    assert 'aria-controls="siteNav"' in response.text
    assert "data-app-shell" in response.text
    assert "data-sidebar" in response.text
    assert "data-sidebar-toggle" in response.text
    assert 'data-nav-group="operacao"' in response.text
    assert 'data-nav-group="comunicacao"' in response.text
    assert response.text.index('aria-label="Clientes e contatos"') < response.text.index(
        'aria-label="E-mails"'
    )
    assert 'aria-label="Campanhas"' in response.text
    assert 'localStorage.getItem("adbalancas-nav-collapsed")' in response.text
    assert (
        'aria-label="Breadcrumb"' not in response.text
    )  # home has no redundant breadcrumb


def test_today_limits_each_section_and_links_to_complete_lists(db):
    today = datetime.now(ZoneInfo(get_settings().assistant_timezone)).date()
    customer = Client(razao_social="Cliente sintético da agenda")
    db.add(customer)
    db.flush()
    db.add_all(
        [
            Task(titulo="Tarefa atrasada sintética", status="a_fazer", prazo=today - timedelta(days=1)),
            Task(titulo="Tarefa futura sintética", status="a_fazer", prazo=today + timedelta(days=2)),
            Task(titulo="Tarefa sem prazo sintética", status="a_fazer"),
            *[Task(titulo=f"Tarefa do dia {index}", status="a_fazer", prazo=today, ordem=index)
              for index in range(7)],
            *[ServiceCall(client_id=customer.id, summary=f"Serviço da agenda {index}", opened_on=today)
              for index in range(6)],
            *[Lancamento(tipo="pagar" if index % 2 else "receber",
                         descricao=f"Conta da agenda {index}", valor=Decimal("20.00"),
                         data_vencimento=today + timedelta(days=index - 1))
              for index in range(5)],
        ]
    )
    db.commit()

    with TestClient(app) as client:
        home = client.get("/")
        agenda = client.get("/web/agenda")

    assert home.status_code == 200
    assert 'href="/web/services/new"' in home.text
    assert 'href="/web/board/new"' in home.text
    for key, total, links in (
        ("attention", 9, ('href="/web/agenda#prioridades"',)),
        ("agenda", 7, ('href="/web/board"',)),
        ("services", 6, ('href="/web/services"',)),
        ("finance", 5, ('href="/web/contas-a-pagar"', 'href="/web/contas-a-receber"')),
    ):
        card = home.text.split(f'data-today-section="{key}"', 1)[1].split("</section>", 1)[0]
        assert re.search(fr">{total} no total<", card)
        assert len(re.findall(r"<li[ >]", card)) == 3
        for link in links:
            assert link in card
    assert "Tarefa do dia 6" not in home.text
    assert "Tarefa futura sintética" not in home.text
    assert "Tarefa sem prazo sintética" not in home.text
    assert "Serviço da agenda 5" not in home.text
    assert "Conta da agenda 4" not in home.text
    assert "Sugestão de horários para hoje" not in home.text

    assert agenda.status_code == 200
    assert 'id="prioridades"' in agenda.text
    assert "Conta da agenda 0" in agenda.text
    assert "Tarefa do dia 6" in agenda.text
    assert "Tarefa futura sintética" in agenda.text
    assert "Tarefa sem prazo sintética" in agenda.text
    assert "Sugestão de horários para hoje" in agenda.text
    assert 'href="/web/agenda/config"' in agenda.text


def test_messages_page_explains_sync_status_and_never_offers_email_mutations(db):
    with TestClient(app) as client:
        response = client.get("/web/mensagens")

    assert response.status_code == 200
    assert "Atualização de e-mails" in response.text
    assert "não altera flags" in response.text
    assert "Enviar" not in response.text.split("<main", 1)[1].split("</main>", 1)[0]
    assert "Excluir" not in response.text


def test_messages_page_separates_operational_work_from_information_and_review(db):
    settings = get_settings()
    now = datetime(2026, 10, 2, 10, tzinfo=ZoneInfo("America/Recife"))
    common = {
        "provider": settings.email_provider,
        "mailbox_key": settings.email_sync_mailbox_key,
        "thread_reference": "synthetic-thread",
        "sender": "fixture@example.test",
        "seen": True,
        "received_at": now,
        "last_seen_at": now,
    }
    emails = [
        InboxEmail(
            **common,
            reference="synthetic-operational",
            subject="Pedido de orçamento",
            summary="Solicito orçamento para serviço técnico.",
            category="customer_quote_request",
            confidence_band="high",
            destination="task",
            classification_reason="Pedido de orçamento explícito.",
            priority="normal",
            review_status="classified",
        ),
        InboxEmail(
            **common,
            reference="synthetic-information",
            subject="Newsletter de promoção",
            summary="Oferta especial.",
            category="informational",
            confidence_band="high",
            destination="classification_only",
            classification_reason="Conteúdo promocional.",
            priority="low",
            review_status="classified",
        ),
        InboxEmail(
            **common,
            reference="synthetic-review",
            subject="Cotação",
            summary="Segue a cotação para avaliação.",
            category="other_review",
            confidence_band="low",
            destination="review",
            classification_reason="Contexto insuficiente.",
            priority="low",
            review_status="pending",
        ),
    ]
    db.add_all(emails)
    db.commit()

    with TestClient(app) as client:
        response = client.get("/web/mensagens")

    assert response.status_code == 200
    assert 'data-message-tab="operational"' in response.text
    assert 'aria-selected="true"' in response.text
    assert 'data-message-panel="informational"' in response.text
    assert 'data-message-panel="review"' in response.text
    assert 'id="messages-informational"' in response.text
    assert 'id="messages-review"' in response.text
    assert 'aria-labelledby="tab-informational" hidden' in response.text
    assert 'aria-labelledby="tab-review" hidden' in response.text
    assert "Operacionais" in response.text
    assert "Informativos" in response.text
    assert "Revisar" in response.text
    assert 'data-message-row data-bucket="operational"' in response.text
    assert 'data-message-row data-bucket="informational"' in response.text
    assert 'data-message-row data-bucket="review"' in response.text
    operational_panel = response.text.split('id="messages-operational"', 1)[1].split(
        "</section>", 1
    )[0]
    assert "Pedido de orçamento" in operational_panel
    assert 'data-message-assistant="' in operational_panel
    assert "Próxima ação sugerida" in operational_panel
    assert "<details" in operational_panel
    assert "Newsletter de promoção" not in operational_panel
    assert "Cotação" not in operational_panel


def test_messages_pause_and_category_review_only_change_local_projection(db):
    settings = get_settings()
    sync_state = EmailSyncState(
        provider=settings.email_provider, mailbox_key=settings.email_sync_mailbox_key
    )
    email = InboxEmail(
        provider=settings.email_provider,
        mailbox_key=settings.email_sync_mailbox_key,
        reference="synthetic-route-message",
        thread_reference="",
        sender="Sintético",
        subject="Mensagem de teste",
        received_at=datetime(2026, 10, 2, 10, tzinfo=ZoneInfo("America/Recife")),
        seen=False,
        summary="Resumo de teste",
        category="other_review",
        confidence_band="low",
        destination="review",
        classification_reason="Teste",
        priority="normal",
        review_status="pending",
        last_seen_at=datetime(2026, 10, 2, 10, tzinfo=ZoneInfo("America/Recife")),
    )
    db.add_all([sync_state, email])
    db.commit()

    with TestClient(app, follow_redirects=False) as client:
        pause = client.post("/web/mensagens/sync-state", data={"action": "pause"})
        review = client.post(
            f"/web/mensagens/{email.id}/review", data={"category": "informational"}
        )

    db.refresh(sync_state)
    db.refresh(email)
    assert pause.status_code == 303
    assert review.status_code == 303
    assert sync_state.paused is True
    assert email.category == "informational"
    assert email.review_status == "reviewed"



def test_messages_status_requires_background_jobs(monkeypatch):
    from app.routers import pages

    monkeypatch.setattr(pages.settings, "email_sync_enabled", True)
    monkeypatch.setattr(pages.settings, "background_jobs_enabled", False)
    with TestClient(app) as client:
        response = client.get("/web/mensagens")

    assert response.status_code == 200
    assert "Atualização automática desligada" in response.text
    assert "Retomar atualização" not in response.text
    assert "Pausar atualização" not in response.text
